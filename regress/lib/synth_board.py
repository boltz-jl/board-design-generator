"""Small synthetic .kicad_pcb boards for regression cases and tests of the clean-up tools (KiCad 10 format: net
names in items, no net table). Standard library only; KiCad loads what it writes.

    from synth_board import board, write
    text = board(tracks=[track("SIG", (0, 0), (5, 0))], pads=[pad("R1", "1", "SIG", (0, 0))])
    write(folder / "b.kicad_pcb", text)          # also writes b.kicad_pro (the tools refuse a board without one)
"""
import hashlib
import json
from pathlib import Path

_n = [0]


def _uuid(*parts):
    _n[0] += 1
    h = hashlib.sha1("::".join(map(str, parts + (_n[0],))).encode()).hexdigest()
    return "%s-%s-%s-%s-%s" % (h[:8], h[8:12], h[12:16], h[16:20], h[20:32])


def track(net, start, end, width=0.2, layer="F.Cu", locked=False):
    return {"net": net, "start": start, "end": end, "width": width, "layer": layer, "locked": locked}


def chain(net, pts, width=0.2, layer="F.Cu", locked=False):
    return [track(net, a, c, width, layer, locked) for a, c in zip(pts, pts[1:])]


def via(net, at, size=0.6, drill=0.3, locked=False):
    return {"net": net, "at": at, "size": size, "drill": drill, "locked": locked}


def pad(ref, num, net, at, size=(0.8, 0.8), layer="F.Cu", shape="rect"):
    return {"ref": ref, "num": num, "net": net, "at": at, "size": size, "layer": layer, "shape": shape}


def zone(net, layer, outline, fill=None):
    """A zone; ``fill``: its filled polygon as saved (default: the outline itself)."""
    return {"net": net, "layer": layer, "outline": outline, "fill": fill if fill is not None else outline}


def _q(s):
    return '"%s"' % str(s).replace("\\", "\\\\").replace('"', '\\"')


def _n6(v):
    return ("%.6f" % v).rstrip("0").rstrip(".")


def _xy(p):
    return "%s %s" % (_n6(p[0]), _n6(p[1]))


def board(tracks=(), vias=(), pads=(), zones=(), outline=(-5, -10, 35, 15), inner=0):
    cu = ["F.Cu"] + ["In%d.Cu" % i for i in range(1, inner + 1)] + ["B.Cu"]
    ids = {"F.Cu": 0, "B.Cu": 2, **{"In%d.Cu" % i: 2 + 2 * i for i in range(1, inner + 1)}}
    L = ["(kicad_pcb", "\t(version 20260206)", '\t(generator "pcbnew")', '\t(generator_version "10.0")',
         "\t(general\n\t\t(thickness 1.6)\n\t\t(legacy_teardrops no)\n\t)", '\t(paper "A4")', "\t(layers"]
    L += ["\t\t(%d %s signal)" % (ids[c], _q(c)) for c in cu]
    L += ['\t\t(25 "Edge.Cuts" user)', '\t\t(5 "F.SilkS" user "F.Silkscreen")', '\t\t(31 "F.CrtYd" user '
          '"F.Courtyard")', '\t\t(35 "F.Fab" user)', "\t)", "\t(setup\n\t\t(pad_to_mask_clearance 0)\n\t)"]
    x0, y0, x1, y1 = outline
    L.append("\t(gr_rect\n\t\t(start %s)\n\t\t(end %s)\n\t\t(stroke\n\t\t\t(width 0.05)\n\t\t\t(type default)\n\t\t)"
             "\n\t\t(fill no)\n\t\t(layer \"Edge.Cuts\")\n\t\t(uuid %s)\n\t)" % (_xy((x0, y0)), _xy((x1, y1)),
                                                                            _q(_uuid("edge"))))
    for p in pads:
        L.append("\t(footprint \"synth:%s\"\n\t\t(layer %s)\n\t\t(uuid %s)\n\t\t(at %s)\n"
                 "\t\t(property \"Reference\" %s\n\t\t\t(at 0 -1 0)\n\t\t\t(layer \"F.SilkS\")\n\t\t\t(uuid %s)\n"
                 "\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 0.5 0.5)\n\t\t\t\t\t(thickness 0.1)\n\t\t\t\t)\n"
                 "\t\t\t)\n\t\t)\n"
                 "\t\t(attr smd)\n"
                 "\t\t(pad %s smd %s\n\t\t\t(at 0 0)\n\t\t\t(size %s)\n\t\t\t(layers %s)\n\t\t\t(net %s)\n"
                 "\t\t\t(uuid %s)\n\t\t)\n\t)"
                 % (p["ref"] + "_" + p["num"], _q(p["layer"]), _q(_uuid("fp", p["ref"], p["num"])), _xy(p["at"]),
                    _q(p["ref"]), _q(_uuid("ref", p["ref"], p["num"])), _q(p["num"]), p["shape"], _xy(p["size"]),
                    _q(p["layer"]), _q(p["net"]), _q(_uuid("pad", p["ref"], p["num"]))))
    for t in tracks:
        L.append("\t(segment\n\t\t(start %s)\n\t\t(end %s)\n\t\t(width %s)\n%s\t\t(layer %s)\n\t\t(net %s)\n"
                 "\t\t(uuid %s)\n\t)" % (_xy(t["start"]), _xy(t["end"]), _n6(t["width"]),
                                        "\t\t(locked yes)\n" if t["locked"] else "", _q(t["layer"]), _q(t["net"]),
                                        _q(_uuid("seg", t["start"], t["end"]))))
    for v in vias:
        L.append("\t(via\n\t\t(at %s)\n\t\t(size %s)\n\t\t(drill %s)\n%s\t\t(layers \"F.Cu\" \"B.Cu\")\n"
                 "\t\t(net %s)\n\t\t(uuid %s)\n\t)" % (_xy(v["at"]), _n6(v["size"]), _n6(v["drill"]),
                                                      "\t\t(locked yes)\n" if v["locked"] else "", _q(v["net"]),
                                                      _q(_uuid("via", v["at"]))))
    for z in zones:
        pts = " ".join("(xy %s)" % _xy(p) for p in z["outline"])
        fpts = " ".join("(xy %s)" % _xy(p) for p in z["fill"])
        L.append("\t(zone\n\t\t(net %s)\n\t\t(net_name %s)\n\t\t(layer %s)\n\t\t(uuid %s)\n\t\t(hatch edge 0.5)\n"
                 "\t\t(connect_pads\n\t\t\t(clearance 0.2)\n\t\t)\n\t\t(min_thickness 0.2)\n\t\t(fill yes\n"
                 "\t\t\t(thermal_gap 0.3)\n\t\t\t(thermal_bridge_width 0.3)\n\t\t)\n\t\t(polygon\n\t\t\t(pts %s)\n"
                 "\t\t)\n\t\t(filled_polygon\n\t\t\t(layer %s)\n\t\t\t(pts %s)\n\t\t)\n\t)"
                 % (_q(z["net"]), _q(z["net"]), _q(z["layer"]), _q(_uuid("zone", z["net"])), pts, _q(z["layer"]),
                    fpts))
    L.append("\t(embedded_fonts no)\n)\n")
    return "\n".join(L)


def write(path, text, pro=None):
    path = Path(path)
    path.write_text(text, encoding="utf-8", newline="\n")
    path.with_suffix(".kicad_pro").write_text(json.dumps(pro or {"board": {"design_settings": {}}}),
                                              encoding="utf-8")
    return path
