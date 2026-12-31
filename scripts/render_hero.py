#!/usr/bin/env python3
"""Render a static hero frame of the Vector Hoops 3D embedding atlas.

Source data: ~/workspace/vector-hoops assets/projections/embed3d.json (master)
- 12,966 NBA player-seasons, PCA 3D coordinates of the served 64-d MTNN v5
  embeddings, kmeans k=8 clusters (STATED in the file's own meta, not eyeballed).
- Rotation is fixed (az ~ -25deg, tilt ~ 15deg), perspective projection.
- Colors: Okabe-Ito CVD-safe palette (same as hoops' embed3d.js); the
  black-swatch cluster is rendered as moss gray so it reads on the dark board.
- Axes are arbitrary units -- no axis labels drawn (binding honesty rule).

Output: hero-atlas.png, night-board dark (#0C110D), 1600x900.

Usage:
  render_hero.py [out.png]            render (SRC=/tmp/embed3d.json)
  render_hero.py --callouts           print the hero callout positions and
                                      per-cluster season counts used by
                                      index.html, derived from SRC

The landing page pins three named callouts and an eight-cluster legend
onto this render. Cluster names there are each cluster's average stat
profile (mean era-z per feature over its members, from vector-hoops
assets/vectors.json joined on name+season; top features name the
cluster). They are NOT the vectors.json cluster labels: those clusters
are a different, permuted assignment, and copying them would mislabel
the colors. Callout positions below come from the same projection as
the render, so a label sits on its season's actual dot.
"""
import json, math, sys
from collections import Counter
from PIL import Image, ImageDraw

SRC = "/tmp/embed3d.json"
W, H = 1600, 900
BG = (12, 17, 13)  # night-board void

PALETTE = ["#0072B2", "#D55E00", "#009E73", "#CC79A7",
           "#56B4E9", "#E69F00", "#8A9A8B", "#F0E442"]  # c6 -> moss (was black)

# (name, season) exactly as they appear in embed3d.json. Chosen as
# recognizable exemplars of three spread-out clusters: the orange
# shooters (c1), the green rim protectors (c2), the yellow scoring
# engines (c7). --callouts asserts each season's cluster.
CALLOUTS = [("Kyle Korver", "2014-15", 1),
            ("Ben Wallace", "2002-03", 2),
            ("LeBron James", "2012-13", 7)]

def hexrgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))

pal = [hexrgb(c) for c in PALETTE]

def load_points(d):
    """Return [{name, season, c, pca}] for v4 columnar or legacy format."""
    if "points" in d:  # legacy pre-quantization format
        return [{"name": p.get("name"), "season": p.get("season"),
                 "c": p["c"], "pca": p["pca"]} for p in d["points"]]
    meta = d["meta"]
    assert meta["format"] == 4, f"unsupported embed3d format {meta['format']}"
    names, base = meta["names"], meta.get("season_base", 1996)
    pts, name_idx = [], 0
    for i, (dn, m) in enumerate(zip(d["n"], d["m"])):
        name_idx += dn
        year = base + (m >> 9)
        pts.append({
            "name": names[name_idx],
            "season": f"{year}-{str(year + 1)[-2:]}",
            "c": m & 7,
            "pca": [d["pca"][3 * i + k] / 1000 for k in range(3)],
        })
    return pts

def project(pts):
    """Attach px/py (1600x900 render pixels) using the hero projection."""
    cx = sum(p["pca"][0] for p in pts) / len(pts)
    cy = sum(p["pca"][1] for p in pts) / len(pts)
    cz = sum(p["pca"][2] for p in pts) / len(pts)
    az, tilt = math.radians(-25), math.radians(15)
    ca, sa, ct, st = math.cos(az), math.sin(az), math.cos(tilt), math.sin(tilt)
    for p in pts:
        x, y, z = p["pca"][0] - cx, p["pca"][1] - cy, p["pca"][2] - cz
        x1 = x * ca - z * sa
        z1 = x * sa + z * ca
        y1 = y * ct - z1 * st
        z2 = y * st + z1 * ct
        p["proj"] = (x1, y1, z2)
    zs = [p["proj"][2] for p in pts]
    zmin, zmax = min(zs), max(zs)
    f = (zmax - zmin) * 1.6
    span = max(p["proj"][0] for p in pts) - min(p["proj"][0] for p in pts)
    span_y = max(p["proj"][1] for p in pts) - min(p["proj"][1] for p in pts)
    scale = min(W * 0.92 / span, H * 0.92 / span_y)
    for p in pts:
        x, y, z = p["proj"]
        s = f / (f + (z - (zmin + zmax) / 2))
        p["px"] = W / 2 + x * scale * s
        p["py"] = H / 2 - y * scale * s
        p["depth"] = (z - zmin) / (zmax - zmin)
    return pts

def main():
    args = [a for a in sys.argv[1:] if a != "--callouts"]
    out = args[0] if args else "/tmp/hero-atlas.png"
    d = json.load(open(SRC))
    pts = project(load_points(d))
    assert len(pts) == 12966, f"expected 12966 points, got {len(pts)}"

    if "--callouts" in sys.argv:
        by_key = {(p["name"], p["season"]): p for p in pts}
        for name, season, cluster in CALLOUTS:
            p = by_key[(name, season)]
            assert p["c"] == cluster, f"{name} {season}: cluster {p['c']} != {cluster}"
            print(f"{name} {season} c={p['c']} {PALETTE[p['c']]} "
                  f"left={p['px'] / W * 100:.1f}% top={p['py'] / H * 100:.1f}% "
                  f"depth={p['depth']:.2f}")
        counts = Counter(p["c"] for p in pts)
        for c in range(8):
            print(f"cluster {c} {PALETTE[c]} n={counts[c]}")
        seasons = sorted(p["season"] for p in pts)
        print(f"seasons {seasons[0]}..{seasons[-1]} "
              f"built_at={d['meta'].get('built_at')}")
        return

    img = Image.new("RGBA", (W, H), BG + (255,))
    lay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(lay)
    # far -> near so near points paint on top
    for p in sorted(pts, key=lambda p: p["proj"][2]):
        r = 1.2 + 2.2 * p["depth"]
        alpha = int(70 + 150 * p["depth"])
        col = pal[p["c"] % 8] + (alpha,)
        dr.ellipse([p["px"] - r, p["py"] - r, p["px"] + r, p["py"] + r], fill=col)
    img = Image.alpha_composite(img, lay).convert("RGB")
    img.save(out, optimize=True)
    print(f"wrote {out}")

if __name__ == "__main__":
    main()
