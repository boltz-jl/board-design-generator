"""A stand-in for KiCad's `pcbnew` module, enough for the regression cases to run board-design-generator's KiCad tools without KiCad.

The board comes from a JSON file beside the board path (`BOARD.kicad_pcb` -> `BOARD.fake.json`); the .kicad_pcb text
itself is still read by the tools that parse it (stack-up). Units: internal nanometres, as KiCad. Geometry follows
KiCad's rules where a case depends on it: HitTest(point, accuracy) on a track is true when the point lies within
half the track width plus the accuracy of its centre line; on a pad, within the pad's box grown by the accuracy.

JSON:
  {"layers": ["F.Cu", "B.Cu"], "min_clearance": 0.2, "hole_clearance": 0.25,
   "footprints": [{"ref", "value", "fpid", "layer": "F.Cu", "fields": {"MPN": ...}, "dnp": false,
                   "pads": [{"num", "net", "x", "y", "w", "h", "attr": "smd|pth", "layers": ["F.Cu"]}]}],
   "tracks": [{"net", "layer", "start": [x, y], "end": [x, y], "width"}],   (mm)
   "vias": [{"net", "x", "y", "width", "drill"}], "edge_circles": [{"x", "y", "r"}],
   "nets": ["GND"]}   (optional: without it GetNetsByName ends the tool, StopFake)

Save(path) writes the footprints' changed values, fields and do-not-populate marks to path's .fake.json.
Calls the cases do not need raise AttributeError, so a tool that grows a new pcbnew call shows up as a failing case.
"""
import json
import math
import os

F_Cu, B_Cu = 0, 31
_INNER = {f"In{i}.Cu": i for i in range(1, 31)}
F_Mask, B_Mask, F_Paste, B_Paste, F_SilkS, B_SilkS, Edge_Cuts = 39, 38, 35, 34, 37, 36, 44
PCB_LAYER_ID_COUNT = 64
PAD_ATTRIB_PTH, PAD_ATTRIB_SMD, PAD_ATTRIB_CONN, PAD_ATTRIB_NPTH = 0, 1, 2, 3
SHAPE_T_CIRCLE = 3
PCB_TRACE_T, PCB_VIA_T = 1, 2
LAYER_NAMES = {F_Cu: "F.Cu", B_Cu: "B.Cu", **{v: k for k, v in _INNER.items()}, F_Mask: "F.Mask", B_Mask: "B.Mask",
               F_Paste: "F.Paste", B_Paste: "B.Paste", F_SilkS: "F.SilkS", B_SilkS: "B.SilkS", Edge_Cuts: "Edge.Cuts"}
LAYER_IDS = {v: k for k, v in LAYER_NAMES.items()}


def ToMM(v):
    return v / 1e6


def FromMM(v):
    return int(round(v * 1e6))


def IsCopperLayer(layer):
    return layer == F_Cu or layer == B_Cu or 1 <= layer <= 30


class VECTOR2I:
    def __init__(self, x, y=None):
        if y is None:            # copy constructor
            x, y = x.x, x.y
        self.x, self.y = int(x), int(y)


def _seg_dist(p, a, b):
    ax, ay, bx, by, px, py = a.x, a.y, b.x, b.y, p.x, p.y
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


class SEG:
    def __init__(self, a, b):
        self.a, self.b = a, b

    def Distance(self, p):
        return _seg_dist(p, self.a, self.b)


class _Item:
    net = ""

    def GetNetname(self):
        return self.net


class Pad(_Item):
    def __init__(self, d):
        self.num, self.net = str(d.get("num", "1")), d.get("net", "")
        self.pos = VECTOR2I(FromMM(d.get("x", 0)), FromMM(d.get("y", 0)))
        self.w, self.h = FromMM(d.get("w", 0.5)), FromMM(d.get("h", 0.5))
        self.attr = PAD_ATTRIB_PTH if d.get("attr") == "pth" else PAD_ATTRIB_SMD
        self.layers = {LAYER_IDS[n] for n in d.get("layers", ["F.Cu"])}

    def GetAttribute(self):
        return self.attr

    def GetPosition(self):
        return self.pos

    def IsOnLayer(self, layer):
        return layer in self.layers

    def HitTest(self, p, accuracy=0):
        return (abs(p.x - self.pos.x) <= self.w / 2 + accuracy and abs(p.y - self.pos.y) <= self.h / 2 + accuracy)


class Footprint:
    def __init__(self, d):
        self.d = d
        self.pads = [Pad(p) for p in d.get("pads", [])]

    def GetReference(self):
        return self.d["ref"]

    def GetValue(self):
        return self.d.get("value", "")

    def SetValue(self, value):
        self.d["value"] = value

    def SetDNP(self, dnp):
        self.d["dnp"] = bool(dnp)

    def SetField(self, name, text):
        self.d.setdefault("fields", {})[name] = text

    def GetFPIDAsString(self):
        return self.d.get("fpid", "Lib:Part")

    def GetLayer(self):
        return LAYER_IDS[self.d.get("layer", "F.Cu")]

    def Pads(self):
        return self.pads

    def IsDNP(self):
        return bool(self.d.get("dnp"))

    def IsBoardOnly(self):
        return False

    def IsExcludedFromBOM(self):
        return False

    def HasField(self, name):
        return name in self.d.get("fields", {})

    def GetFieldText(self, name):
        return self.d.get("fields", {}).get(name, "")


class Track(_Item):
    def __init__(self, d):
        self.net, self.layer = d.get("net", ""), LAYER_IDS[d.get("layer", "F.Cu")]
        self.a = VECTOR2I(FromMM(d["start"][0]), FromMM(d["start"][1]))
        self.b = VECTOR2I(FromMM(d["end"][0]), FromMM(d["end"][1]))
        self.w = FromMM(d.get("width", 0.25))
        self.locked = bool(d.get("locked"))

    def GetClass(self):
        return "PCB_TRACK"

    def Type(self):
        return PCB_TRACE_T

    def GetStart(self):
        return self.a

    def GetEnd(self):
        return self.b

    def GetLayer(self):
        return self.layer

    def GetWidth(self, layer=None):
        return self.w

    def GetLength(self):
        return math.hypot(self.b.x - self.a.x, self.b.y - self.a.y)

    def IsLocked(self):
        return self.locked

    def HitTest(self, p, accuracy=0):
        return _seg_dist(p, self.a, self.b) <= self.w / 2 + accuracy


class Via(_Item):
    def __init__(self, d):
        self.net = d.get("net", "")
        self.pos = VECTOR2I(FromMM(d["x"]), FromMM(d["y"]))
        self.w, self.drill = FromMM(d.get("width", 0.6)), FromMM(d.get("drill", 0.3))

    def GetClass(self):
        return "PCB_VIA"

    def Type(self):
        return PCB_VIA_T

    def GetPosition(self):
        return self.pos

    def GetWidth(self, layer=None):
        return self.w

    def GetDrillValue(self):
        return self.drill

    def IsOnLayer(self, layer):
        return IsCopperLayer(layer)


class _Box:
    def __init__(self, w, h):
        self.w, self.h = w, h

    def GetWidth(self):
        return self.w

    def GetHeight(self):
        return self.h


class _Circle:
    def __init__(self, d):
        self.c, self.r = VECTOR2I(FromMM(d["x"]), FromMM(d["y"])), FromMM(d["r"])

    def GetLayer(self):
        return Edge_Cuts

    def GetShape(self):
        return SHAPE_T_CIRCLE

    def GetCenter(self):
        return self.c

    def GetRadius(self):
        return self.r

    def GetWidth(self):
        return FromMM(0.05)


class _DesignSettings:
    def __init__(self, d):
        self.m_MinClearance = FromMM(d.get("min_clearance", 0.1))
        self.m_HoleClearance = FromMM(d.get("hole_clearance", 0.25))


class Board:
    def __init__(self, path):
        with open(os.path.splitext(path)[0] + ".fake.json", encoding="utf-8") as fh:
            self.d = json.load(fh)
        self.fps = [Footprint(f) for f in self.d.get("footprints", [])]
        self.tracks = [Track(t) for t in self.d.get("tracks", [])] + [Via(v) for v in self.d.get("vias", [])]
        self.enabled = {LAYER_IDS[n] for n in self.d.get("layers", ["F.Cu", "B.Cu"])}

    def GetFootprints(self):
        return self.fps

    def GetPads(self):
        return [p for f in self.fps for p in f.Pads()]

    def GetTracks(self):
        return self.tracks

    def Zones(self):
        return []

    def GetDrawings(self):
        return [_Circle(c) for c in self.d.get("edge_circles", [])]

    def IsLayerEnabled(self, layer):
        return layer in self.enabled

    def GetLayerName(self, layer):
        return LAYER_NAMES.get(layer, f"L{layer}")

    def GetLayerID(self, name):
        return LAYER_IDS.get(name, -1)

    def GetDesignSettings(self):
        return _DesignSettings(self.d)

    def GetBoardEdgesBoundingBox(self):
        return _Box(FromMM(self.d.get("width", 50)), FromMM(self.d.get("height", 40)))

    def GetNetsByName(self):
        if "nets" in self.d:
            return {n: n for n in self.d["nets"]}
        raise StopFake("GetNetsByName")

    def Save(self, path):
        with open(os.path.splitext(path)[0] + ".fake.json", "w", encoding="utf-8") as fh:
            json.dump(self.d, fh)


class StopFake(Exception):
    """Raised where the stand-in ends: a case that only needs a tool's start catches it in run_tool.py."""


class ZONE_FILLER:
    def __init__(self, board):
        pass

    def Fill(self, zones):
        return True


def LoadBoard(path):
    return Board(path)
