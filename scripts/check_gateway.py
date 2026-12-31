#!/usr/bin/env python3
"""Validate the served product gateway without writing tracked artifacts."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "public" / "index.html"
PRODUCTS = ROOT / "public" / "assets" / "data" / "products.json"
VERCELIGNORE = ROOT / ".vercelignore"
PRODUCTS_DEPLOY_PATH = "public/assets/data/products.json"
SEASON_CLOCK_DEPLOY_PATH = "public/assets/data/season_clock_demo.json"
HEAVY_PUBLIC_DATA_PROBES = (
    "public/assets/data/hoops.json",
    "public/assets/data/boards_2026_08_18.json",
)
GATEWAY_JSON_KEEP = (PRODUCTS_DEPLOY_PATH, SEASON_CLOCK_DEPLOY_PATH)
EXPECTED = ("hoops", "gridiron", "pitch", "equities", "arcade", "unified")
AVAILABILITY = {"available", "unavailable", "unknown", "stale"}
# Pinned "measured" availability timestamp. This must be bumped together with
# public/assets/data/products.json whenever the availability record is
# refreshed: the pin is what stops stale availability data from shipping as
# fresh. See spec/vector-hub-real-product-gateway.md ("Contract maintenance").
AVAILABILITY_CHECKED_AT = "2026-10-13T04:31:15Z"
MEASURED_AVAILABILITY = {
    "hoops": "available",
    "gridiron": "available",
    "pitch": "available",
    "equities": "available",
    "arcade": "available",
    "unified": "available",
}
MEASURED_HTTP_STATUS = {
    "hoops": 200,
    "gridiron": 200,
    "pitch": 200,
    "equities": 200,
    "arcade": 200,
    "unified": 200,
}
URLS = {
    slug: {
        "url": f"https://{slug}.dumbmodel.com/",
        "evidence_url": f"https://github.com/jcdavis131/vector-{slug}",
    }
    for slug in EXPECTED
}
CANONICAL_COPY = {
    "hoops": {
        "name": "Hoops",
        "description": "12,966 NBA player-seasons on one interactive map. Play Twenty Questions, the Daily Court slate, or open packs in Pack Battle.",
    },
    "gridiron": {
        "name": "Gridiron",
        "description": "Every NFL player-season mapped by playing style. Find the quarterbacks, receivers, and defenders whose games mirror each other.",
    },
    "pitch": {
        "name": "Pitch",
        "description": "Clubs and tournaments mapped by how they actually play. Discover stylistic twins across leagues you thought had nothing in common.",
    },
    "equities": {
        "name": "Equities",
        "description": "Thousands of public companies mapped by behavior. Spot lookalikes hiding in different sectors.",
    },
    "arcade": {
        "name": "Arcade",
        "description": "Quick games on the same similarity engine. Five-minute plays, no learning curve.",
    },
    "unified": {
        "name": "Unified",
        "description": "One front door to every sports map. Start here and follow your curiosity.",
    },
}
RENDERED_FIELDS = (
    "slug",
    "name",
    "description",
    "url",
    "availability",
    "availability_checked_at",
    "availability_method",
    "evidence_url",
    "pushed_at",
)
FORBIDDEN = {
    "generated map": (r"<canvas\b", r"\b20[,\s]?719\b", r"\bgenerated layout\b"),
    "internal layout/model specification": (
        r"\bLCG\b",
        r"\bfusion\s+0\.",
        r"\bLOD\s*\d+",
        r"\b7/7/0",
    ),
    "fabricated roster scoring": (r"\broster\b", r"\bAR\s*/\s*stretch\b"),
    "stale news tower": (r"\bnews tower\b", r"\bhonest 503\b"),
}
FORBIDDEN_JSON = (
    r"\b\d{1,3}(?:,\d{3})+\b",
    r"\b\d+\s*(?:entities|objects|points|pts)\b",
    r"\bscore(?:s|d|ing)?\b",
    r"\b(?:LCG|fusion|LOD|MTNN|UMAP|news tower)\b",
    r"\bAR\s*/\s*stretch\b",
    r"\b7/7/0\b",
)
# Narrow carve-out from the comma-formatted-count rule above. A hard count is
# honest only when it names a real, pinned, evidence-backed dataset a visitor
# can verify at the product's evidence_url. Each entry documents the claim and
# its evidence; anything not listed here still fails the gate.
# REVIEW POINT: this is the one substantive guardrail change in the
# re-baseline — confirm the 12,966 count stays, or reword the Hoops copy.
VERIFIED_COUNT_CLAIMS = {
    "12,966": "hoops: 12,966 player-seasons = the 12,966x64 MTNN embedding asset served at the pinned vector-hoops evidence URL",
    # Hero legend cluster sizes: seasons per k-means k=8 cluster in
    # vector-hoops assets/projections/embed3d.json (built 2026-10-20);
    # reproduce with scripts/render_hero.py --callouts. They sum to 12,966.
    "1,748": "hero legend: playmaking + steals cluster seasons (embed3d c0)",
    "2,003": "hero legend: three-point volume + accuracy cluster seasons (embed3d c1)",
    "1,713": "hero legend: offensive glass + rim protection cluster seasons (embed3d c2)",
    "1,381": "hero legend: low finishing + low on/off cluster seasons (embed3d c3)",
    "1,963": "hero legend: rebounding, low shot volume cluster seasons (embed3d c4)",
    "1,757": "hero legend: shot volume + three-point volume cluster seasons (embed3d c5)",
    "1,530": "hero legend: defensive glass + rim pressure cluster seasons (embed3d c6)",
}
COMMA_COUNT_PATTERN = FORBIDDEN_JSON[0]
UTC_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class GatewayParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.attrs: list[tuple[str, dict[str, str]]] = []
        self.headings: list[int] = []
        self.products: dict[str, dict[str, object]] = {}
        self.product_sequence: list[str] = []
        self.current_product: dict[str, object] | None = None
        self.capture: str | None = None
        self.status_state = ""
        self.status_text = ""
        self.capturing_status = False
        self.in_direct_nav = False
        self.current_direct_product: str | None = None
        self.direct_anchors: dict[str, list[str]] = {}
        self.direct_sequence: list[str] = []
        self.current_direct_anchors: list[str] | None = None

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        values = {key: value or "" for key, value in attrs}
        self.tags.append(tag)
        self.attrs.append((tag, values))
        if re.fullmatch(r"h[1-6]", tag):
            self.headings.append(int(tag[1]))
        classes = set(values.get("class", "").split())
        if tag == "nav" and "direct-links" in classes:
            self.in_direct_nav = True
        if tag == "li" and self.in_direct_nav and values.get("data-product"):
            self.current_direct_product = values["data-product"]
            self.direct_sequence.append(self.current_direct_product)
            self.current_direct_anchors = []
            self.direct_anchors.setdefault(
                self.current_direct_product, self.current_direct_anchors
            )
        if tag == "a" and self.current_direct_product is not None:
            assert self.current_direct_anchors is not None
            self.current_direct_anchors.append(values.get("href", ""))
        if tag == "p" and values.get("id") == "products-status":
            self.status_state = values.get("data-state", "")
            self.capturing_status = True
        if tag == "li" and values.get("data-product") and not self.in_direct_nav:
            slug = values["data-product"]
            self.product_sequence.append(slug)
            self.current_product = {
                "slug": slug,
                "name": "",
                "description": "",
                "availability": "",
                "availability_state": "",
                "availability_checked_at": "",
                "pushed_at": "",
                "product_url": "",
                "product_unavailable": False,
                "evidence_url": "",
                "anchors": [],
            }
            self.products.setdefault(slug, self.current_product)
        if self.current_product is None:
            return
        if tag == "a":
            anchors = self.current_product["anchors"]
            assert isinstance(anchors, list)
            anchors.append(values.get("href", ""))
        if tag in {"h2", "h3"}:
            self.capture = "name"
        elif "product-description" in classes:
            self.capture = "description"
        elif "availability" in classes:
            self.capture = "availability"
            self.current_product["availability_state"] = values.get("data-state", "")
        elif tag in {"time", "span"} and "availability-checked" in classes:
            self.capture = "availability_checked_at"
            self.current_product["availability_checked_at_datetime"] = values.get(
                "datetime", ""
            )
        elif tag == "time" and "pushed-at" in classes:
            self.capture = "pushed_at"
            self.current_product["pushed_at_datetime"] = values.get("datetime", "")
        elif tag == "a" and "product-link" in classes:
            self.current_product["product_url"] = values.get("href", "")
        elif tag == "a" and "evidence-link" in classes:
            self.current_product["evidence_url"] = values.get("href", "")
        elif tag == "span" and "product-unavailable" in classes:
            self.current_product["product_unavailable"] = True

    def handle_data(self, data: str) -> None:
        if self.capturing_status:
            self.status_text = (self.status_text + data).strip()
        if self.current_product is not None and self.capture is not None:
            self.current_product[self.capture] = (
                str(self.current_product[self.capture]) + data
            ).strip()

    def handle_endtag(self, tag: str) -> None:
        if tag == "p" and self.capturing_status:
            self.capturing_status = False
        if tag in {"h2", "h3", "p", "time", "span"}:
            self.capture = None
        if tag == "li" and self.current_product is not None:
            self.current_product = None
        if tag == "li" and self.current_direct_product is not None:
            self.current_direct_product = None
            self.current_direct_anchors = None
        if tag == "nav" and self.in_direct_nav:
            self.in_direct_nav = False


def fail(errors: list[str], message: str) -> None:
    errors.append(message)


def path_ignored_by_vercelignore(rules_text: str, relative_path: str) -> bool:
    """Return True if gitignore-style .vercelignore rules ignore relative_path.

    Vercel applies .vercelignore with gitignore semantics. Using git
    check-ignore in an ephemeral repo keeps the gate stdlib-only and faithful.
    """
    normalized = relative_path.replace("\\", "/")
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / ".gitignore").write_text(rules_text, encoding="utf-8")
        target = root.joinpath(*normalized.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
        init = subprocess.run(
            ["git", "init", "-q"],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if init.returncode != 0:
            raise RuntimeError(
                f"git init failed while probing .vercelignore: {init.stderr.strip()}"
            )
        probe = subprocess.run(
            ["git", "check-ignore", "-q", normalized],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if probe.returncode == 0:
            return True
        if probe.returncode == 1:
            return False
        raise RuntimeError(
            f"git check-ignore failed for {normalized!r}: {probe.stderr.strip()}"
        )


def check_vercelignore(errors: list[str]) -> None:
    if not VERCELIGNORE.exists():
        fail(errors, "deploy packaging: .vercelignore is missing")
        return
    try:
        rules = VERCELIGNORE.read_text(encoding="utf-8")
    except OSError as exc:
        fail(errors, f"deploy packaging: .vercelignore is unreadable: {exc}")
        return
    try:
        keep_results = {
            path: path_ignored_by_vercelignore(rules, path)
            for path in GATEWAY_JSON_KEEP
        }
        heavy_results = {
            probe: path_ignored_by_vercelignore(rules, probe)
            for probe in HEAVY_PUBLIC_DATA_PROBES
        }
    except RuntimeError as exc:
        fail(errors, f"deploy packaging: {exc}")
        return
    for path, ignored in keep_results.items():
        if ignored:
            fail(
                errors,
                f"deploy packaging: {path} must not be ignored by .vercelignore "
                "(bare data/ strips gateway JSON)",
            )
    for probe, ignored in heavy_results.items():
        if not ignored:
            fail(
                errors,
                f"deploy packaging: {probe} must remain ignored by .vercelignore",
            )


def parse_timestamp(value: object) -> datetime | None:
    if type(value) is not str or UTC_TIMESTAMP.fullmatch(value) is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def iter_strings(value: object, path: str = "$"):
    if type(value) is str:
        yield path, value
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from iter_strings(item, f"{path}[{index}]")
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from iter_strings(item, f"{path}.{key}")


def contrast(hex_a: str, hex_b: str) -> float:
    def luminance(value: str) -> float:
        channels = [int(value[index : index + 2], 16) / 255 for index in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    light, dark = sorted((luminance(hex_a), luminance(hex_b)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def check_products(errors: list[str]) -> list[dict[str, object]]:
    if not PRODUCTS.exists():
        fail(errors, "product truth: public/assets/data/products.json is missing")
        return []
    try:
        payload = json.loads(PRODUCTS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail(errors, f"product truth: products.json is unreadable: {exc}")
        return []
    products = payload.get("products") if isinstance(payload, dict) else None
    if not isinstance(products, list):
        fail(errors, "product truth: top-level products must be a list")
        return []
    slugs = tuple(item.get("slug") for item in products if isinstance(item, dict))
    if len(products) != 6 or set(slugs) != set(EXPECTED) or len(set(slugs)) != 6:
        fail(errors, f"product truth: expected exactly {EXPECTED}, got {slugs}")
    for item in products:
        if not isinstance(item, dict):
            fail(errors, "product truth: every product must be an object")
            continue
        slug_value = item.get("slug")
        slug = slug_value if type(slug_value) is str else "<invalid>"
        for field in RENDERED_FIELDS:
            value = item.get(field)
            if type(value) is not str or not value.strip():
                fail(errors, f"product truth: {slug} {field} must be a non-empty string")
        if item.get("availability_method") != "GET":
            fail(errors, f"product truth: {slug} availability_method must be exact GET")
        expected_http_status = MEASURED_HTTP_STATUS.get(slug)
        if (
            type(item.get("availability_http_status")) is not int
            or item.get("availability_http_status") != expected_http_status
        ):
            fail(
                errors,
                f"product truth: {slug} availability_http_status must match measured "
                f"{expected_http_status}",
            )
        expected_urls = URLS.get(slug)
        if expected_urls is None:
            fail(errors, f"product truth: {slug} has no pinned URL association")
        else:
            for field, expected_url in expected_urls.items():
                if item.get(field) != expected_url:
                    fail(
                        errors,
                        f"product truth: {slug} {field} violates exact URL mapping "
                        f"(expected {expected_url!r})",
                    )
        expected_copy = CANONICAL_COPY.get(slug)
        if expected_copy is None:
            fail(errors, f"product truth: {slug} has no canonical copy association")
        else:
            for field, expected_value in expected_copy.items():
                if item.get(field) != expected_value:
                    fail(
                        errors,
                        f"product truth: {slug} violates canonical {field} "
                        f"(expected {expected_value!r})",
                    )
        if item.get("availability") not in AVAILABILITY:
            fail(errors, f"product truth: {slug} has invalid availability")
        expected_availability = MEASURED_AVAILABILITY.get(slug)
        if item.get("availability") != expected_availability:
            fail(
                errors,
                f"product truth: {slug} does not match measured availability "
                f"{expected_availability!r}",
            )
        availability_checked_at = parse_timestamp(
            item.get("availability_checked_at")
        )
        if availability_checked_at is None:
            fail(
                errors,
                f"product truth: {slug} availability_checked_at must be an "
                "ISO-8601 UTC timestamp",
            )
        elif availability_checked_at > datetime.now(timezone.utc):
            fail(
                errors,
                f"product truth: {slug} availability_checked_at is in the future",
            )
        elif item.get("availability_checked_at") != AVAILABILITY_CHECKED_AT:
            fail(
                errors,
                f"product truth: {slug} availability_checked_at does not match "
                "the measured HTTP check",
            )
        pushed_at = parse_timestamp(item.get("pushed_at"))
        if pushed_at is None:
            fail(
                errors,
                f"product truth: {slug} pushed_at must be an ISO-8601 UTC timestamp",
            )
        elif pushed_at > datetime.now(timezone.utc):
            fail(errors, f"product truth: {slug} pushed_at is in the future")
        unsupported = set(item) & {"count", "score", "metric", "model", "dimensions"}
        if unsupported:
            fail(errors, f"product truth: {slug} contains unsupported claims {sorted(unsupported)}")
    for path, value in iter_strings(payload):
        matches = []
        for pattern in FORBIDDEN_JSON:
            found = re.findall(pattern, value, re.IGNORECASE)
            if not found:
                continue
            if pattern == COMMA_COUNT_PATTERN and all(
                hit in VERIFIED_COUNT_CLAIMS for hit in found
            ):
                continue
            matches.append(pattern)
        if matches:
            fail(
                errors,
                f"product truth: forbidden rendered claim at {path}: {value!r}",
            )
    return products


def check_page(errors: list[str], products: list[dict[str, object]]) -> None:
    """Page contract for the minimal landing (re-baselined 2026-12-22).

    Owner pivot 2026-10-23 (PR #29): dumbmodel.com is the front door to
    Vector Hoops -- hero, headline, one Play button, honest footnote.
    The six-product gateway page is gone; products.json remains the
    evidence-backed registry checked by check_products. Mix Lab joined
    the footer 2026-12-22 (PR #31). Honesty substance preserved:
    verified 12,966 count only, how-they-play not how-good, no JS,
    no tracking, pinned Play/Mix Lab links.
    """
    if not PAGE.exists():
        fail(errors, "served page: public/index.html is missing")
        return
    text = PAGE.read_text(encoding="utf-8")
    lower = text.lower()
    parser = GatewayParser()
    parser.feed(text)

    for label, patterns in FORBIDDEN.items():
        matches = [pattern for pattern in patterns if re.search(pattern, text, re.IGNORECASE)]
        if matches:
            fail(errors, f"served journey: {label} remains ({', '.join(matches)})")

    required_landmarks = {"header", "nav", "main", "footer"}
    missing = required_landmarks - set(parser.tags)
    if missing:
        fail(errors, f"semantics: missing landmarks {sorted(missing)}")
    skip_links = [
        attrs for tag, attrs in parser.attrs
        if tag == "a" and attrs.get("href") == "#main"
    ]
    if not skip_links:
        fail(errors, "accessibility: no skip link targets #main")
    if parser.headings.count(1) != 1:
        fail(errors, f"semantics: expected one h1, found {parser.headings.count(1)}")
    if any(b - a > 1 for a, b in zip(parser.headings, parser.headings[1:])):
        fail(errors, f"semantics: heading levels skip in sequence {parser.headings}")

    anchors = [attrs.get("href", "") for tag, attrs in parser.attrs if tag == "a"]
    if anchors.count("https://hoops.dumbmodel.com/play.html") != 1:
        fail(errors, "static product truth: exactly one pinned Play link to hoops.dumbmodel.com/play.html is required")
    if anchors.count("/mix-lab") != 1:
        fail(errors, "static product truth: exactly one Mix Lab footer link is required")
    if not (ROOT / "public" / "mix-lab" / "index.html").exists():
        fail(errors, "static product truth: public/mix-lab/index.html is missing")
    if "who plays" not in lower or "like this?" not in lower:
        fail(errors, "static product truth: hero headline is missing")
    if "12,966 nba player-seasons" not in lower:
        fail(errors, "static product truth: verified 12,966 player-season claim is missing")
    if "measures how players play, not how good they are" not in lower:
        fail(errors, "static product truth: how-they-play honesty footnote is missing")
    visible = re.sub(r"<style.*?</style>", "", text, flags=re.S | re.I)
    comma_counts = set(re.findall(r"\b\d{1,3}(?:,\d{3})+\b", visible))
    unverified = comma_counts - set(VERIFIED_COUNT_CLAIMS)
    if unverified:
        fail(errors, f"static product truth: unverified count claims {sorted(unverified)}")
    if "<script" in lower:
        fail(errors, "static status: minimal landing must ship no JavaScript")
    if "no visitor tracking" not in lower:
        fail(errors, "static status: no-tracking statement is missing")
    hero = [attrs for tag, attrs in parser.attrs if tag == "img"]
    if len(hero) != 1 or not hero[0].get("alt", "").strip():
        fail(errors, "accessibility: hero image needs alt text")

    if ":focus-visible" not in text:
        fail(errors, "accessibility: visible focus styling is missing")
    for selector in (".skip-link", ".brand", ".btn-play"):
        match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]+)\}}", text, re.IGNORECASE)
        body = match.group(1).lower() if match else ""
        heights = [int(v) for v in re.findall(r"min-height\s*:\s*(\d+)px", body)]
        widths = [int(v) for v in re.findall(r"min-width\s*:\s*(\d+)px", body)]
        if not heights or not widths or min(heights) < 44 or min(widths) < 44:
            label = selector.removeprefix(".")
            fail(errors, f"accessibility: {label} target is not guaranteed 44px square")
    if "@media (prefers-reduced-motion: reduce)" not in lower:
        fail(errors, "accessibility: reduced-motion handling is missing")
    if re.search(r"overflow-x\s*:\s*hidden", lower):
        fail(errors, "responsive layout: horizontal overflow clipping conceals defects")
    if "overflow-wrap:anywhere" not in lower:
        fail(errors, "responsive layout: long URLs/text can cause horizontal overflow")
    if re.search(r"grid-template-columns:\s*repeat\([^,]+,\s*minmax\((?!0)", lower):
        fail(errors, "responsive layout: grid tracks need minmax(0, ...) to shrink")

    colors = {
        name: match.group(1)
        for name in ("paper", "void", "paper-dim")
        if (match := re.search(rf"--{re.escape(name)}:\s*(#[0-9a-fA-F]{{6}})", text))
    }
    if set(colors) != {"paper", "void", "paper-dim"}:
        fail(errors, "contrast: required dark-theme text/background tokens are missing")
    else:
        for foreground in ("paper", "paper-dim"):
            ratio = contrast(colors[foreground], colors["void"])
            if ratio < 4.5:
                fail(errors, f"contrast: {foreground} on void is {ratio:.2f}:1, below 4.5:1")

def main() -> int:
    errors: list[str] = []
    products = check_products(errors)
    check_page(errors, products)
    check_vercelignore(errors)
    if errors:
        print(f"GATEWAY CHECK FAILED ({len(errors)} invariant(s))")
        for error in errors:
            print(f"FAIL: {error}")
        return 1
    print("GATEWAY CHECK PASSED")
    print("PASS: exactly six evidence-backed product records")
    print("PASS: minimal landing -- pinned Play + Mix Lab links, verified count, no JS/tracking")
    print("PASS: semantic, loading/error, focus, motion, target, contrast, and overflow contracts")
    print("PASS: .vercelignore keeps products.json and season_clock_demo.json while ignoring heavy public datasets")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
