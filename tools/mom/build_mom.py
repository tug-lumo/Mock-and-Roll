"""M.O.M. (Q-Tech Series One), the autonomous family car from "Murder Car", as a parametric
blocking asset for Mock & Roll. Everything is built from CFG below; nothing is hand-modelled.

    blender -b --factory-startup -P tools/mom/build_mom.py -- --out ./export/ [--ship assets/vehicles/mom] [--no-render]

Writes to --out:
  mom.blend                source: rigs (driven custom properties), state toggles, helpers
  mom_<state>.glb          one Mock & Roll model per state (clean, bloodied, hood_crumpled, ...)
  mom_helpers.glb          collision hull, footprints, actor marks, camera mounts
  previews/*.png           four exterior three-quarters, interior from the rear-centre mount, top-down footprint
  textures/*.png           every generated texture (also packed into the .blend and the .glb files)
  README.md, report.json   names of every rig / state / mark / mount; triangle counts and dimensions
--ship copies the state .glb files somewhere else too (the app loads them from assets/vehicles/mom).

Repo conventions (tools/prep-vehicle.py, docs/brief.md "vehicle pack"): metres, glTF Y-up, nose to -X,
left-hand drive (driver on Blender -Y = app +Z), origin on the floor at the centre of the footprint.
"""
import argparse
import json
import math
import os
import random
import shutil
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector, geometry

# =============================================================================== config
CFG = {
    # overall, metres
    "length": 4.80, "width": 1.95, "height": 1.68, "wheelbase": 2.90, "clearance": 0.18,
    # wheels
    "wheel_radius": 0.37, "rim_radius": 0.25, "tire_width": 0.25, "track_half": 0.82,
    "arch_radius": 0.44, "well_inner_y": 0.66,
    # body stations along X (from the centre; -X is the nose)
    "cowl_x": -1.15, "windshield_top_x": -0.20, "front_door_x": -0.95, "b_pillar": (0.20, 0.32),
    "rear_door_end_x": 1.00, "c_pillar_end_x": 1.10, "quarter_end_x": 1.58, "roof_end_x": 1.80,
    "tail_glass_end_x": 2.20, "roof_glass_margin": (0.10, 0.12),
    # heights and half-widths
    "roof_rail": 0.08, "roof_crown": 0.065, "hood_z": (0.87, 1.00), "deck_z": 1.06,
    "belt_z": {"nose": 0.86, "cowl": 0.94, "b": 0.97, "quarter": 1.01, "tail": 1.00},
    "shoulder_half": 0.925, "sill_half": 0.93, "sill_z": 0.30, "mid_z": (0.60, 0.64),
    "top_half": 0.70, "hood_half": 0.72, "tail_top_half": 0.62,
    "nose_round": 0.16, "end_sweep": (0.15, 0.10), "bulge": 0.02, "panel": 0.025,   # end_sweep: plan-view sweep of nose / tail corners
    # cabin
    "floor_z": 0.34,
    "front_seat": {"y": 0.40, "cushion_x": (-0.42, 0.08), "top_z": 0.60, "back_h": 0.64, "recline": 20},
    "rear_seat": {"y": 0.42, "cushion_x": (0.70, 1.20), "top_z": 0.62, "back_h": 0.64, "recline": 18, "half": 0.64},
    "eye_front": (0.17, 1.26), "eye_rear": (1.27, 1.27),
    "steering_hub": (-0.55, 0.90), "steering_base": (-0.80, 0.80), "steering_radius": 0.18,
    # rig ranges
    "door_open": 70, "hood_open": 60, "tailgate_open": 90, "glovebox_open": 80, "trunk_floor_open": 85,
    "seat_fold": 108, "steer_max": 35, "steering_max": 540, "tray_reach": 0.45,
    # colours (linear)
    "paint": (0.60, 0.61, 0.63), "chrome": (0.95, 0.95, 0.96), "trim": (0.015, 0.015, 0.017),
    "interior": (0.42, 0.40, 0.37), "dash": (0.045, 0.045, 0.05), "leather": (0.72, 0.68, 0.62),
    "strip_color": (0.35, 0.65, 1.0), "dome_color": (1.0, 0.85, 0.70), "burn": (1.0, 0.35, 0.05),
    # budgets
    "tri_budget": 150000, "tri_target": 60000,
}
STATES = ["clean", "bloodied", "hood_crumpled", "hood_off_windshield_out", "burning"]
DEG = math.pi / 180.0

L = CFG["length"]; W = CFG["width"]; X0 = -L / 2; X1 = L / 2
XA = CFG["wheelbase"] / 2                      # axle |x|
XCOWL = CFG["cowl_x"]; XWT = CFG["windshield_top_x"]; XFD = CFG["front_door_x"]
XB0, XB1 = CFG["b_pillar"]; XRD = CFG["rear_door_end_x"]; XC1 = CFG["c_pillar_end_x"]
XQ1 = CFG["quarter_end_x"]; XRE = CFG["roof_end_x"]; XTGB = CFG["tail_glass_end_x"]
RG0 = XWT + CFG["roof_glass_margin"][0]; RG1 = XRE - CFG["roof_glass_margin"][1]
ZR = CFG["height"] - CFG["roof_rail"] - CFG["roof_crown"]   # roof edge height
F_COLS = [-1.0, -0.82, -0.55, -0.28, 0.0, 0.28, 0.55, 0.82, 1.0]   # end-face columns (fraction of half-width)
ROUND_D = [0.34, 0.46, 0.60, 0.78]                                # stations rounding each end

COLL, MAT, REG = {}, {}, {"rigs": [], "props": [], "marks": [], "mounts": [], "helpers": [], "notes": []}
TEX_DIR = ""


def log(*a):
    print("[mom]", *a, flush=True)


# =============================================================================== scene basics
def reset_scene():
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    for c in list(bpy.data.collections):
        bpy.data.collections.remove(c)
    for blocks in (bpy.data.meshes, bpy.data.materials, bpy.data.images, bpy.data.cameras,
                   bpy.data.lights, bpy.data.curves):
        for b in list(blocks):
            blocks.remove(b)
    sc = bpy.context.scene
    sc.unit_settings.system = "METRIC"
    sc.unit_settings.scale_length = 1.0
    sc.frame_set(1)


def make_collections():
    sc = bpy.context.scene
    for name in ("MOM_body", "MOM_interior", "MOM_glass", "MOM_rigs", "MOM_states", "MOM_helpers"):
        c = bpy.data.collections.new(name)
        sc.collection.children.link(c)
        COLL[name] = c
    for s in STATES[1:]:
        c = bpy.data.collections.new("state_" + s)
        COLL["MOM_states"].children.link(c)
        COLL["state_" + s] = c


def mesh_obj(name, bm, coll, mat_keys, smooth=None):
    """bmesh -> object. smooth=None: flat; a number: smooth with edges sharper than that (deg) kept sharp."""
    bm.normal_update()
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    for k in mat_keys:
        me.materials.append(MAT[k])
    if smooth is not None:
        me.shade_smooth()
        me.set_sharp_from_angle(angle=math.radians(smooth))
    ob = bpy.data.objects.new(name, me)
    COLL[coll].objects.link(ob)
    return ob


def empty(name, coll, loc=(0, 0, 0), size=0.1, kind="PLAIN_AXES", matrix=None):
    ob = bpy.data.objects.new(name, None)
    ob.empty_display_type = kind
    ob.empty_display_size = size
    if matrix is not None:
        ob.matrix_world = matrix
    else:
        ob.location = loc
    COLL[coll].objects.link(ob)
    return ob


def attach(child, parent):
    """Parent keeping the world placement. Meshes get their data moved into the parent's frame, so
    every node under a pivot sits at identity and the pivot alone carries the motion."""
    bpy.context.view_layer.update()
    pw = parent.matrix_world.copy()
    cw = child.matrix_world.copy()
    local = pw.inverted() @ cw
    child.parent = parent
    child.matrix_parent_inverse = Matrix.Identity(4)
    if child.type == "MESH" and child.data.users == 1:
        child.data.transform(local)
        child.matrix_basis = Matrix.Identity(4)
    else:
        child.matrix_basis = local


def descendants(ob):
    out = []
    for c in ob.children:
        out.append(c)
        out += descendants(c)
    return out


# =============================================================================== props + drivers
def add_prop(ob, name, default, lo=None, hi=None, desc="", subtype=None):
    ob[name] = default
    kw = {"description": desc}
    if lo is not None:
        kw.update(min=lo, soft_min=lo)
    if hi is not None:
        kw.update(max=hi, soft_max=hi)
    if subtype:
        kw["subtype"] = subtype
    try:
        kw["default"] = default
        ob.id_properties_ui(name).update(**kw)
    except Exception:
        kw.pop("default", None)
        ob.id_properties_ui(name).update(**kw)
    try:
        ob.property_overridable_library_set('["%s"]' % name, True)
    except Exception:
        pass
    rng = "" if lo is None else "%g to %g" % (lo, hi)
    REG["props"].append((ob.name, name, default if not isinstance(default, (list, tuple)) else tuple(round(v, 3) for v in default), rng, desc))


def drive(owner, path, expr, vars, index=-1):
    fc = owner.driver_add(path, index) if index >= 0 else owner.driver_add(path)
    d = fc.driver
    d.type = "SCRIPTED"
    for vname, (ob, prop) in vars.items():
        v = d.variables.new()
        v.name = vname
        v.type = "SINGLE_PROP"
        t = v.targets[0]
        t.id_type = "OBJECT"
        t.id = ob
        t.data_path = prop
    d.expression = expr
    return fc


def hide_when(ob, expr, vars):
    for p in ("hide_viewport", "hide_render"):
        drive(ob, p, expr, vars)


def rig(name, loc, props, desc, matrix=None, size=0.15):
    r = empty(name, "MOM_rigs", loc, size, "ARROWS", matrix)
    for p in props:
        add_prop(r, *p)
    REG["rigs"].append((name, desc))
    return r


def pivot(name, parent, size=0.08):
    p = empty(name, "MOM_rigs", (0, 0, 0), size, "SINGLE_ARROW")
    p.parent = parent
    p.matrix_parent_inverse = Matrix.Identity(4)
    p.matrix_basis = Matrix.Identity(4)
    return p


# =============================================================================== textures (generated, baked to PNG)
FONT = {
    "A": [" ### ", "#   #", "#   #", "#####", "#   #", "#   #", "#   #"],
    "B": ["#### ", "#   #", "#   #", "#### ", "#   #", "#   #", "#### "],
    "C": [" ### ", "#   #", "#    ", "#    ", "#    ", "#   #", " ### "],
    "D": ["#### ", "#   #", "#   #", "#   #", "#   #", "#   #", "#### "],
    "E": ["#####", "#    ", "#    ", "#### ", "#    ", "#    ", "#####"],
    "F": ["#####", "#    ", "#    ", "#### ", "#    ", "#    ", "#    "],
    "G": [" ### ", "#   #", "#    ", "# ###", "#   #", "#   #", " ####"],
    "H": ["#   #", "#   #", "#   #", "#####", "#   #", "#   #", "#   #"],
    "I": [" ### ", "  #  ", "  #  ", "  #  ", "  #  ", "  #  ", " ### "],
    "K": ["#   #", "#  # ", "# #  ", "##   ", "# #  ", "#  # ", "#   #"],
    "L": ["#    ", "#    ", "#    ", "#    ", "#    ", "#    ", "#####"],
    "M": ["#   #", "## ##", "# # #", "# # #", "#   #", "#   #", "#   #"],
    "N": ["#   #", "##  #", "# # #", "#  ##", "#   #", "#   #", "#   #"],
    "O": [" ### ", "#   #", "#   #", "#   #", "#   #", "#   #", " ### "],
    "P": ["#### ", "#   #", "#   #", "#### ", "#    ", "#    ", "#    "],
    "Q": [" ### ", "#   #", "#   #", "#   #", "# # #", "#  # ", " ## #"],
    "R": ["#### ", "#   #", "#   #", "#### ", "# #  ", "#  # ", "#   #"],
    "S": [" ####", "#    ", "#    ", " ### ", "    #", "    #", "#### "],
    "T": ["#####", "  #  ", "  #  ", "  #  ", "  #  ", "  #  ", "  #  "],
    "U": ["#   #", "#   #", "#   #", "#   #", "#   #", "#   #", " ### "],
    "V": ["#   #", "#   #", "#   #", "#   #", "#   #", " # # ", "  #  "],
    "W": ["#   #", "#   #", "#   #", "# # #", "# # #", "## ##", "#   #"],
    "Y": ["#   #", "#   #", " # # ", "  #  ", "  #  ", "  #  ", "  #  "],
    "Z": ["#####", "    #", "   # ", "  #  ", " #   ", "#    ", "#####"],
    "0": [" ### ", "#   #", "#  ##", "# # #", "##  #", "#   #", " ### "],
    "1": ["  #  ", " ##  ", "  #  ", "  #  ", "  #  ", "  #  ", " ### "],
    "2": [" ### ", "#   #", "    #", "   # ", "  #  ", " #   ", "#####"],
    "3": ["#### ", "    #", "    #", " ### ", "    #", "    #", "#### "],
    "4": ["   # ", "  ## ", " # # ", "#  # ", "#####", "   # ", "   # "],
    "5": ["#####", "#    ", "#### ", "    #", "    #", "#   #", " ### "],
    "6": [" ### ", "#    ", "#    ", "#### ", "#   #", "#   #", " ### "],
    "7": ["#####", "    #", "   # ", "  #  ", " #   ", " #   ", " #   "],
    "8": [" ### ", "#   #", "#   #", " ### ", "#   #", "#   #", " ### "],
    "9": [" ### ", "#   #", "#   #", " ####", "    #", "    #", " ### "],
    ".": ["     ", "     ", "     ", "     ", "     ", " ##  ", " ##  "],
    "-": ["     ", "     ", "     ", " ### ", "     ", "     ", "     "],
    ":": ["     ", " ##  ", " ##  ", "     ", " ##  ", " ##  ", "     "],
}


def canvas(w, h, color, alpha=1.0):
    a = np.zeros((h, w, 4), np.float32)
    a[..., :3] = color
    a[..., 3] = alpha
    return a


def text_width(text, s):
    return len(text) * 6 * s - s


def draw_text(a, text, x, y, s, c):
    for ch in text:
        g = FONT.get(ch)
        if g:
            for r, row in enumerate(g):
                for col, px in enumerate(row):
                    if px == "#":
                        a[y + r * s:y + (r + 1) * s, x + col * s:x + (col + 1) * s, :3] = c
                        a[y + r * s:y + (r + 1) * s, x + col * s:x + (col + 1) * s, 3] = 1.0
        x += 6 * s


def draw_text_c(a, text, y, s, c):
    draw_text(a, text, (a.shape[1] - text_width(text, s)) // 2, y, s, c)


def draw_line(a, x0, y0, x1, y1, c, w=2):
    n = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
    h = w // 2
    for t in np.linspace(0, 1, n):
        x = int(round(x0 + (x1 - x0) * t)); y = int(round(y0 + (y1 - y0) * t))
        a[max(0, y - h):y + h + 1, max(0, x - h):x + h + 1, :3] = c


def make_image(name, a):
    h, w = a.shape[:2]
    img = bpy.data.images.new(name, w, h, alpha=True)
    img.pixels.foreach_set(np.flipud(a).astype(np.float32).ravel())   # Blender rows run bottom-up
    path = os.path.join(TEX_DIR, name + ".png")
    img.filepath_raw = path
    img.file_format = "PNG"
    img.save()
    try:
        img.pack()
    except Exception as e:
        log("couldn't pack", name, e)
    return img


def build_textures():
    rnd = np.random.default_rng(7)
    T = {}
    # Route map for the centre console.
    a = canvas(512, 320, (0.02, 0.04, 0.08))
    for x in range(0, 512, 36):
        draw_line(a, x, 0, x + 40, 319, (0.10, 0.16, 0.26), 3)
    for y in range(20, 320, 30):
        draw_line(a, 0, y, 511, y - 12, (0.10, 0.16, 0.26), 2)
    draw_line(a, 0, 250, 511, 120, (0.16, 0.24, 0.36), 7)
    route = [(60, 290), (60, 205), (190, 190), (230, 120), (380, 104), (450, 50)]
    for p, q in zip(route, route[1:]):
        draw_line(a, p[0], p[1], q[0], q[1], (0.10, 0.85, 1.0), 6)
    a[283:297, 53:67, :3] = (1, 1, 1)
    a[42:58, 442:458, :3] = (1.0, 0.25, 0.2)
    a[0:34, :, :3] = (0.01, 0.02, 0.04)
    draw_text(a, "SCHOOL RUN", 12, 10, 2, (0.85, 0.9, 1.0))
    draw_text(a, "ETA 08:12", 512 - 12 - text_width("ETA 08:12", 2), 10, 2, (0.10, 0.85, 1.0))
    T["route"] = make_image("tex_screen_route", a)
    # "MILES TO CRITICAL" countdown for the dash display.
    a = canvas(512, 192, (0.0, 0.0, 0.0))
    draw_text_c(a, "MILES TO CRITICAL", 16, 3, (1.0, 0.12, 0.08))
    draw_text_c(a, "12.4", 66, 14, (1.0, 0.10, 0.06))
    T["countdown"] = make_image("tex_screen_countdown", a)
    # Headrest displays: Q-Tech brand loop.
    a = canvas(384, 224, (0.01, 0.012, 0.015))
    draw_text_c(a, "M.O.M", 34, 12, (0.92, 0.94, 0.97))
    draw_text_c(a, "MODERN. OPTIMIZED. MOTORS.", 140, 2, (0.55, 0.60, 0.66))
    draw_text_c(a, "Q-TECH SERIES ONE", 178, 2, (0.30, 0.65, 1.0))
    T["headrest"] = make_image("tex_screen_headrest", a)
    # Red battery panel, etched battery symbol.
    a = canvas(256, 256, (0.55, 0.03, 0.03))
    a[..., :3] *= (0.92 + 0.08 * rnd.random((256, 256, 1))).astype(np.float32)
    ink = (0.28, 0.01, 0.01)
    for (x0, y0, x1, y1) in ((48, 84, 208, 92), (48, 164, 208, 172), (48, 84, 56, 172), (200, 84, 208, 172), (208, 112, 222, 144)):
        a[y0:y1, x0:x1, :3] = ink
    a[124:132, 76:108, :3] = ink; a[112:144, 88:96, :3] = ink        # +
    a[124:132, 148:180, :3] = ink                                    # -
    draw_text_c(a, "HV", 196, 4, ink)
    T["battery"] = make_image("tex_battery_panel", a)
    # Carbon-fibre 2x2 twill.
    n, c = 128, 8
    a = canvas(n, n, (0.03, 0.03, 0.035))
    yy, xx = np.mgrid[0:n, 0:n]
    cell = ((xx // c) + (yy // c)) % 4 < 2
    u = (xx % c) / c; v = (yy % c) / c
    shade = np.where(cell, 0.02 + 0.06 * np.sin(np.pi * u), 0.02 + 0.06 * np.sin(np.pi * v))
    a[..., 0] = shade; a[..., 1] = shade; a[..., 2] = shade * 1.1
    T["carbon"] = make_image("tex_carbon", a)
    # Stitched leather: channels with twin stitch lines.
    a = canvas(256, 256, CFG["leather"])
    a[..., :3] *= (0.95 + 0.05 * rnd.random((256, 256, 1))).astype(np.float32)
    for y in range(0, 256, 64):
        a[y:y + 3, :, :3] = (0.48, 0.45, 0.40)
        for yy_ in (y + 7, y + 60):
            yy_ %= 256
            for x in range(0, 256, 10):
                a[yy_:yy_ + 2, x:x + 6, :3] = (0.86, 0.83, 0.77)
    T["leather"] = make_image("tex_leather", a)
    # Blood splatter (alpha).
    s = 512
    a = canvas(s, s, (0.22, 0.0, 0.0), 0.0)
    yy, xx = np.mgrid[0:s, 0:s]
    for _ in range(60):
        cx, cy = rnd.normal(s * 0.5, s * 0.17, 2)
        r = abs(rnd.normal(0, 22)) + 3
        m = (xx - cx) ** 2 + (yy - cy) ** 2 < r * r
        a[m, 3] = 0.95
        if rnd.random() < 0.35:                                       # drip
            ln = rnd.uniform(30, 140); w = max(2, r * 0.25)
            m = (abs(xx - cx) < w) & (yy > cy) & (yy < cy + ln)
            a[m, 3] = 0.9
    for _ in range(400):
        cx, cy = rnd.normal(s * 0.5, s * 0.28, 2)
        r = rnd.uniform(1, 5)
        a[(xx - cx) ** 2 + (yy - cy) ** 2 < r * r, 3] = 0.95
    a[..., 0] = 0.18 + 0.12 * rnd.random((s, s))
    T["blood"] = make_image("tex_blood", a)
    # Scratched emblem silver.
    a = canvas(256, 256, (0.78, 0.78, 0.80))
    for _ in range(160):
        x0, y0 = rnd.integers(0, 256, 2); ang = rnd.uniform(0, math.pi); ln = rnd.uniform(10, 90)
        col = (0.98, 0.98, 1.0) if rnd.random() < 0.5 else (0.35, 0.35, 0.37)
        draw_line(a, x0, y0, int(x0 + math.cos(ang) * ln), int(y0 + math.sin(ang) * ln), col, 1)
    T["scratch"] = make_image("tex_scratch", a)
    return T


# =============================================================================== materials (Principled BSDF only)
def principled(m):
    if m.node_tree is None:
        m.use_nodes = True
    return next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED")


def make_mat(key, color, metallic=0.0, rough=0.5, alpha=1.0, emit=None, strength=0.0, image=None,
             image_alpha=False, emit_image=None, coat=0.0, name=None):
    m = bpy.data.materials.new(name or ("MOM_" + key))
    try:
        m.use_nodes = True
    except Exception:
        pass
    p = principled(m)
    nt = m.node_tree
    p.inputs["Base Color"].default_value = (*color, 1.0)
    p.inputs["Metallic"].default_value = metallic
    p.inputs["Roughness"].default_value = rough
    p.inputs["Alpha"].default_value = alpha
    if coat:
        p.inputs["Coat Weight"].default_value = coat
        p.inputs["Coat Roughness"].default_value = 0.03
    if emit:
        p.inputs["Emission Color"].default_value = (*emit, 1.0)
        p.inputs["Emission Strength"].default_value = strength
    if image is not None:
        t = nt.nodes.new("ShaderNodeTexImage"); t.image = image; t.location = (-400, 200)
        nt.links.new(t.outputs["Color"], p.inputs["Base Color"])
        if image_alpha:
            nt.links.new(t.outputs["Alpha"], p.inputs["Alpha"])
    if emit_image is not None:
        t = nt.nodes.new("ShaderNodeTexImage"); t.image = emit_image; t.location = (-400, -200)
        nt.links.new(t.outputs["Color"], p.inputs["Emission Color"])
        p.inputs["Emission Strength"].default_value = strength
    if alpha < 1.0 or image_alpha:
        if hasattr(m, "surface_render_method"):
            m.surface_render_method = "BLENDED"
        if hasattr(m, "blend_method"):
            try:
                m.blend_method = "BLEND"
            except Exception:
                pass
    m.use_backface_culling = False
    MAT[key] = m
    return m


GLASS_WINDOWS = ["windshield", "front_L", "front_R", "rear_L", "rear_R", "quarter_L", "quarter_R", "tailgate", "roof"]


def build_materials(T):
    make_mat("paint", CFG["paint"], 0.85, 0.22, coat=1.0)
    make_mat("carbon", (0.05, 0.05, 0.055), 0.0, 0.30, image=T["carbon"], coat=1.0)
    make_mat("chrome", CFG["chrome"], 1.0, 0.05)
    make_mat("trim", CFG["trim"], 0.0, 0.65)
    make_mat("interior", CFG["interior"], 0.0, 0.85)
    make_mat("dash", CFG["dash"], 0.0, 0.55)
    make_mat("leather", CFG["leather"], 0.0, 0.45, image=T["leather"])
    make_mat("leather_dark", (0.03, 0.03, 0.032), 0.0, 0.45)
    make_mat("carpet", (0.03, 0.03, 0.035), 0.0, 1.0)
    make_mat("tire", (0.02, 0.02, 0.02), 0.0, 0.85)
    make_mat("rim", (0.70, 0.71, 0.73), 1.0, 0.25)
    make_mat("rail", (0.60, 0.60, 0.62), 1.0, 0.35)
    make_mat("steel", (0.50, 0.50, 0.52), 1.0, 0.25)
    make_mat("shield", (0.45, 0.46, 0.48), 1.0, 0.45)
    make_mat("engine", (0.06, 0.06, 0.065), 0.6, 0.5)
    make_mat("battery_panel", (0.55, 0.03, 0.03), 0.2, 0.45, image=T["battery"])
    make_mat("headlight", (0.9, 0.9, 0.9), 0.0, 0.1, emit=(1.0, 0.97, 0.92), strength=6.0)
    make_mat("taillight", (0.25, 0.0, 0.0), 0.0, 0.15, emit=(1.0, 0.0, 0.0), strength=1.5)
    make_mat("led_strip", (0.05, 0.05, 0.05), 0.0, 0.3, emit=CFG["strip_color"], strength=2.5)
    make_mat("dome", (0.9, 0.9, 0.9), 0.0, 0.3, emit=CFG["dome_color"], strength=1.5)
    make_mat("screen_console", (0, 0, 0), 0.0, 0.2, emit_image=T["route"], strength=2.0)
    make_mat("screen_dash", (0, 0, 0), 0.0, 0.2, emit_image=T["countdown"], strength=2.0)
    make_mat("screen_headrest", (0, 0, 0), 0.0, 0.2, emit_image=T["headrest"], strength=2.0)
    make_mat("emblem", CFG["chrome"], 1.0, 0.08)
    make_mat("emblem_scratched", (0.78, 0.78, 0.80), 1.0, 0.45, image=T["scratch"])
    make_mat("mirror", (0.9, 0.92, 0.95), 1.0, 0.0)
    make_mat("blood", (0.22, 0.0, 0.0), 0.0, 0.3, image=T["blood"], image_alpha=True)
    make_mat("burn_glow", (0.2, 0.05, 0.0), 0.0, 0.8, emit=CFG["burn"], strength=8.0)
    make_mat("helper_footprint", (0.9, 0.35, 0.1), 0.0, 0.9, emit=(0.9, 0.35, 0.1), strength=1.0)
    make_mat("helper_doors", (0.1, 0.6, 1.0), 0.0, 0.9, emit=(0.1, 0.6, 1.0), strength=1.0)
    make_mat("helper_hull", (0.2, 0.6, 1.0), 0.0, 0.9, alpha=0.2)
    for w in GLASS_WINDOWS:
        make_mat("glass_" + w, (0.02, 0.025, 0.03), 0.0, 0.04, alpha=0.30)


# =============================================================================== small mesh helpers
def box_uv(bm, s=0.25):
    uv = bm.loops.layers.uv.verify()
    bm.normal_update()
    for f in bm.faces:
        n = f.normal
        ax = max(range(3), key=lambda i: abs(n[i]))
        for lp in f.loops:
            c = lp.vert.co
            lp[uv].uv = ((c.y / s, c.z / s) if ax == 0 else (c.x / s, c.z / s) if ax == 1 else (c.x / s, c.y / s))


def planar_uv(bm, u_axis, v_axis):
    uv = bm.loops.layers.uv.verify()
    u_axis = Vector(u_axis); v_axis = Vector(v_axis)
    us = [v.co.dot(u_axis) for v in bm.verts]; vs = [v.co.dot(v_axis) for v in bm.verts]
    u0, u1, v0, v1 = min(us), max(us), min(vs), max(vs)
    for f in bm.faces:
        for lp in f.loops:
            lp[uv].uv = ((lp.vert.co.dot(u_axis) - u0) / max(1e-6, u1 - u0), (lp.vert.co.dot(v_axis) - v0) / max(1e-6, v1 - v0))


def box_bm(size, center=(0, 0, 0), bevel=0.0, segs=2, rot=None, bm=None, mat=0):
    """Box of `size` around `center`, optionally bevelled and rotated (rot: Matrix 3x3 about the centre)."""
    bm = bm or bmesh.new()
    old_v, old_f = set(bm.verts), set(bm.faces)
    bmesh.ops.create_cube(bm, size=1.0)
    vs = [v for v in bm.verts if v not in old_v]
    for v in vs:
        v.co = Vector((v.co.x * size[0], v.co.y * size[1], v.co.z * size[2]))
    if bevel > 0:
        edges = list({e for v in vs for e in v.link_edges})
        bmesh.ops.bevel(bm, geom=edges, offset=bevel, segments=segs, affect="EDGES", profile=0.5, clamp_overlap=True)
        vs = [v for v in bm.verts if v not in old_v]
    M = Matrix.Translation(Vector(center))
    if rot is not None:
        M = M @ rot.to_4x4()
    bmesh.ops.transform(bm, matrix=M, verts=vs)
    for f in bm.faces:
        if f not in old_f:
            f.material_index = mat
    return bm


def box_obj(name, coll, size, center, mat, bevel=0.0, rot=None, smooth=40, uv=0.25):
    bm = box_bm(size, center, bevel, 2, rot)
    box_uv(bm, uv)
    return mesh_obj(name, bm, coll, [mat], smooth if bevel else None)


def multi_obj(name, coll, parts, mats, smooth=40, uv=0.25):
    """parts: [(size, center, mat_key, bevel, rot)] -> one object."""
    bm = bmesh.new()
    for size, center, mk, bev, rot in parts:
        box_bm(size, center, bev, 2, rot, bm=bm, mat=mats.index(mk))
    box_uv(bm, uv)
    return mesh_obj(name, bm, coll, mats, smooth)


def prism(name, coll, prof, y0, y1, mats, edge_mats=None, cap_mat=None, smooth=35, uv=0.25):
    """Profile in (x, z), extruded along Y."""
    bm = bmesh.new()
    a = [bm.verts.new((x, y0, z)) for x, z in prof]
    b = [bm.verts.new((x, y1, z)) for x, z in prof]
    n = len(prof)
    for i in range(n):
        j = (i + 1) % n
        f = bm.faces.new((a[i], a[j], b[j], b[i]))
        f.material_index = mats.index(edge_mats[i] if edge_mats else mats[0])
    for cap in (bm.faces.new(a), bm.faces.new(list(reversed(b)))):
        cap.material_index = mats.index(cap_mat or mats[0])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    box_uv(bm, uv)
    return mesh_obj(name, bm, coll, mats, smooth)


def cyl_bm(r, depth, center, axis="Z", segs=16, bm=None, mat=0, r2=None):
    bm = bm or bmesh.new()
    rot = {"Z": Matrix.Identity(4), "Y": Matrix.Rotation(math.pi / 2, 4, "X"), "X": Matrix.Rotation(math.pi / 2, 4, "Y")}[axis]
    before = set(bm.faces)
    bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=segs, radius1=r, radius2=r if r2 is None else r2,
                          depth=depth, matrix=Matrix.Translation(Vector(center)) @ rot)
    for f in bm.faces:
        if f not in before:
            f.material_index = mat
    return bm


def ribbon_bm(pts, width, up, bm=None, mat=0):
    """Flat strap along a polyline; `up` is the hint for which way the strap's face points."""
    bm = bm or bmesh.new()
    pts = [Vector(p) for p in pts]
    up = Vector(up)
    rows = []
    for i, p in enumerate(pts):
        d = (pts[min(i + 1, len(pts) - 1)] - pts[max(i - 1, 0)]).normalized()
        side = d.cross(up).normalized() * (width / 2)
        rows.append((bm.verts.new(p - side), bm.verts.new(p + side)))
    for (a0, a1), (b0, b1) in zip(rows, rows[1:]):
        bm.faces.new((a0, a1, b1, b0)).material_index = mat
    return bm


def quad_screen(name, coll, center, right, up, w, h, mat):
    """Flat emissive screen, UVs 0..1 left-to-right / bottom-to-top as the viewer sees it."""
    c = Vector(center); r = Vector(right).normalized() * (w / 2); u = Vector(up).normalized() * (h / 2)
    bm = bmesh.new()
    vs = [bm.verts.new(c - r - u), bm.verts.new(c + r - u), bm.verts.new(c + r + u), bm.verts.new(c - r + u)]
    f = bm.faces.new(vs)
    uv = bm.loops.layers.uv.verify()
    for lp, t in zip(f.loops, ((0, 0), (1, 0), (1, 1), (0, 1))):
        lp[uv].uv = t
    return mesh_obj(name, bm, coll, [mat])


# =============================================================================== body: loft + partition
def interp(x, keys):
    xs = [k[0] for k in keys]; ys = [k[1] for k in keys]
    return float(np.interp(x, xs, ys))


def end_inset(x):
    a, ls = CFG["nose_round"], ROUND_D[-1]
    d = min(x - X0, X1 - x)
    if d >= ls:
        return 0.0
    u = 1 - d / ls
    return a * (1 - math.sqrt(max(0.0, 1 - u * u)))


def roof_z(x):
    hz0, hz1 = CFG["hood_z"]
    if x <= XCOWL:
        t = (x - X0) / (XCOWL - X0)
        return hz0 + (hz1 - hz0) * (1 - (1 - t) ** 2)
    if x <= XWT:
        t = (x - XCOWL) / (XWT - XCOWL)
        return hz1 + (ZR - hz1) * (t + 0.25 * t * (1 - t))
    if x <= XRE:
        return ZR - 0.03 * (x - XWT) / (XRE - XWT)
    xd = X1 - 0.16
    if x <= xd:
        t = (x - XRE) / (xd - XRE)
        z0 = ZR - 0.03
        return z0 - (z0 - CFG["deck_z"]) * (t + 0.3 * t * (1 - t))
    return CFG["deck_z"] - 0.01 * (x - xd) / 0.16


def crown(x):
    c = CFG["roof_crown"]
    return interp(x, [(X0, 0.025), (XCOWL, 0.04), (XWT, c), (XRE, c), (X1 - 0.16, 0.035), (X1, 0.03)])


def half_profile(x):
    """Right half of the cross-section at x: P0 (underbody centre) .. P13 (roof centre), as (y, z)."""
    ins = end_inset(x)
    bz = CFG["belt_z"]
    zf = interp(x, [(X0, 0.33), (-XA - 0.45, 0.24), (-XA + 0.45, CFG["clearance"]), (XA - 0.45, CFG["clearance"]), (XA + 0.50, 0.25), (X1, 0.35)])
    ws = CFG["sill_half"] - ins
    zs = interp(x, [(X0, 0.36), (-XA - 0.45, CFG["sill_z"]), (XA + 0.45, CFG["sill_z"]), (X1, 0.38)])
    wm = W / 2 - ins
    zm = interp(x, [(X0, CFG["mid_z"][0]), (X1, CFG["mid_z"][1])])
    wb = CFG["shoulder_half"] - ins
    zb = interp(x, [(X0, bz["nose"]), (XCOWL, bz["cowl"]), (XB0, bz["b"]), (XQ1, bz["quarter"]), (X1, bz["tail"])])
    wt = interp(x, [(X0, CFG["hood_half"]), (XCOWL, CFG["hood_half"]), (XWT, CFG["top_half"]), (XRE, CFG["top_half"] - 0.01), (X1, CFG["tail_top_half"])]) - 0.6 * ins
    zt = roof_z(x); cr = crown(x)
    P = [(0.0, zf), (ws - 0.10, zf), (ws, zs), (ws + 0.7 * (wm - ws), zs + 0.45 * (zm - zs)), (wm, zm),
         (wm - 0.25 * (wm - wb), zm + 0.55 * (zb - zm)), (wb, zb)]
    dy, dz = wt - wb, zt - zb
    ln = math.hypot(dy, dz) or 1.0
    ny, nz = dz / ln, -dy / ln
    for f in (0.10, 0.50, 0.88):
        b = CFG["bulge"] * math.sin(math.pi * f)
        P.append((wb + dy * f + ny * b, zb + dz * f + nz * b))
    P += [(wt, zt), (0.85 * wt, zt + cr * (1 - 0.85 ** 2)), (0.45 * wt, zt + cr * (1 - 0.45 ** 2)), (0.0, zt + cr)]
    return P


def dxz(z, front):
    """How far the end face sets back from the end line at height z: the top rolls back into the hood /
    tail deck, the bottom tucks under."""
    zc, top, bot, h = (0.62, 0.13, 0.06, 0.30) if front else (0.70, 0.08, 0.05, 0.38)
    t = min(1.0, abs(z - zc) / h)
    return (top if z > zc else bot) * t * t


def station_list():
    keys = [X0, X1] + [X0 + d for d in ROUND_D] + [X1 - d for d in ROUND_D] + \
           [XCOWL, XFD, XWT, RG0, XB0, XB1, XRD, XC1, XQ1, RG1, XRE, XTGB]
    keys = sorted(keys)
    xs = []
    for k in keys:
        if not xs or k - xs[-1] > 0.012:
            xs.append(k)
    out = [xs[0]]
    for a, b in zip(xs, xs[1:]):
        n = int(math.ceil((b - a) / 0.16))
        out += [a + (b - a) * i / n for i in range(1, n + 1)]
    return out


def ring_points(x, end):
    """end: +1 front face, -1 rear face, 0 an ordinary station."""
    P = half_profile(x)

    def X(y, z):
        if not end:
            return x
        return x + end * ((CFG["end_sweep"][0 if end > 0 else 1] if y > 1e-9 else 0.0) + dxz(z, end > 0))
    pts = [(X(0, P[0][1]), 0.0, P[0][1])]
    pts += [(X(y, z), y, z) for (y, z) in P[1:13]]
    pts += [(X(0, P[13][1]), 0.0, P[13][1])]
    pts += [(X(y, z), -y, z) for (y, z) in reversed(P[1:13])]
    return pts


def build_shell():
    xs = station_list()
    bm = bmesh.new()
    lr = bm.faces.layers.int.new("mm_region")
    lb = bm.faces.layers.int.new("mm_band")
    lc = bm.faces.layers.int.new("mm_col")

    def face(vs, reg, band, col):
        f = bm.faces.new(vs)
        f[lr] = reg; f[lb] = band; f[lc] = col
        return f
    rings = []
    for i, x in enumerate(xs):
        end = 1 if i == 0 else (-1 if i == len(xs) - 1 else 0)
        rings.append([bm.verts.new(p) for p in ring_points(x, end)])
    N = len(rings[0])
    for A, B in zip(rings, rings[1:]):
        for a in range(N):
            b = (a + 1) % N
            face([A[a], A[b], B[b], B[a]], 0, a if a < 13 else 25 - a, -1)
    nc = len(F_COLS); mid = nc // 2
    for end_i, reg in ((0, 1), (len(xs) - 1, 2)):
        R = rings[end_i]; x0 = xs[end_i]; sgn = 1 if reg == 1 else -1
        P = half_profile(x0)
        V = {}
        for k in range(1, 13):
            for j, f in enumerate(F_COLS):
                if j == 0:
                    V[(k, j)] = R[26 - k]
                elif j == nc - 1:
                    V[(k, j)] = R[k]
                elif k == 1:
                    continue
                else:
                    z = P[k][1]
                    V[(k, j)] = bm.verts.new((x0 + sgn * (CFG["end_sweep"][reg - 1] * f * f + dxz(z, reg == 1)), f * P[k][0], z))
        face([R[25], R[0]] + [V[(2, j)] for j in range(mid, -1, -1)], reg, 1, -1)
        face([R[0], R[1]] + [V[(2, j)] for j in range(nc - 2, mid - 1, -1)], reg, 1, -1)
        for k in range(2, 12):
            for j in range(nc - 1):
                face([V[(k, j)], V[(k, j + 1)], V[(k + 1, j + 1)], V[(k + 1, j)]], reg, k, j)
        for j in range(nc - 1):
            face([V[(12, j)], V[(12, j + 1)], R[13]], reg, 12, j)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    return bm


def arch_cutters():
    bm = bmesh.new()
    lr = bm.faces.layers.int.new("mm_region")
    lb = bm.faces.layers.int.new("mm_band")
    lc = bm.faces.layers.int.new("mm_col")
    yi = CFG["well_inner_y"]; yo = W / 2 + 0.35
    for xa in (-XA, XA):
        for s in (-1, 1):
            cyl_bm(CFG["arch_radius"], yo - yi, (xa, s * (yi + yo) / 2, CFG["wheel_radius"]), "Y", 40, bm=bm)
    for f in bm.faces:
        f[lr] = 3; f[lb] = -1; f[lc] = -1
    return bm


SIDE_MAT = {2: "carbon", 3: "paint", 4: "paint", 5: "paint", 6: "chrome", 7: "glass", 8: "glass", 9: "carbon"}


def classify(r, k, j, c):
    S = "L" if c.y < 0 else "R"
    x = c.x
    if r == 3:
        return ("body", "trim")
    if r in (1, 2):
        colc = abs((F_COLS[j] + F_COLS[j + 1]) / 2) if j >= 0 else 0.0
        if k <= 2:
            return ("body", "trim")
        if r == 1:
            if k in (3, 4) and colc < 0.55:
                return (None, None)                      # grille opening
            if k == 5 and 0.28 < colc < 0.82:
                return ("headlight_" + S, "headlight")
            return ("body", "paint")
        if k == 5:
            return ("taillight_gate", "taillight") if colc < 0.82 else ("taillight_body_" + S, "taillight")
        if k >= 4 and colc < 0.82:
            return ("tailgate", "paint")
        return ("body", "paint")
    if k <= 1:
        return ("body", "trim")
    if k <= 9:
        door = "F" if XFD <= x <= XB0 else ("R" if XB1 <= x <= XRD else None)
        if door and not (door == "F" and k == 9 and x < XWT):
            if k in (7, 8):
                return (("glass_front_" if door == "F" else "glass_rear_") + S, "glass")
            return ("door_" + door + S, SIDE_MAT[k])
        if k in (7, 8) and XC1 <= x <= XQ1:
            return ("glass_quarter_" + S, "glass")
        if x < XFD or x > XQ1:
            return ("body", "carbon" if k == 2 else "paint")
        return ("body", SIDE_MAT[k] if k <= 6 else "carbon")
    if x < XCOWL:
        return ("hood", "paint")
    if x < XWT:
        return ("glass_windshield", "glass") if k >= 11 else ("body", "carbon")
    if x < XRE:
        if k >= 11 and RG0 <= x <= RG1:
            return ("glass_roof", "glass")
        return ("body", "carbon" if k == 10 else "paint")
    if k >= 11 and x <= XTGB:
        return ("glass_tailgate", "glass")
    return ("tailgate", "paint")


MAT_ORDER = ["paint", "carbon", "chrome", "trim", "headlight", "taillight", "glass"]


def build_body():
    """Loft the shell, cut the wheel arches, split it into panels. Returns {part name: object}."""
    sc = bpy.context.scene
    shell_bm = build_shell()
    me = bpy.data.meshes.new("shell_tmp"); shell_bm.to_mesh(me); shell_bm.free()
    shell = bpy.data.objects.new("shell_tmp", me); sc.collection.objects.link(shell)
    cbm = arch_cutters()
    cme = bpy.data.meshes.new("arch_tmp"); cbm.to_mesh(cme); cbm.free()
    cut = bpy.data.objects.new("arch_tmp", cme); sc.collection.objects.link(cut)
    mod = shell.modifiers.new("arches", "BOOLEAN")
    mod.operation = "DIFFERENCE"; mod.object = cut; mod.solver = "EXACT"
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    cutme = bpy.data.meshes.new_from_object(shell.evaluated_get(dg))
    bpy.data.objects.remove(shell, do_unlink=True); bpy.data.objects.remove(cut, do_unlink=True)
    bpy.data.meshes.remove(me); bpy.data.meshes.remove(cme)

    bm = bmesh.new(); bm.from_mesh(cutme)
    bm.faces.ensure_lookup_table()
    lr = bm.faces.layers.int.get("mm_region"); lb = bm.faces.layers.int.get("mm_band"); lc = bm.faces.layers.int.get("mm_col")
    if lr is None:
        raise RuntimeError("boolean dropped the face tags")
    parts = {}
    for f in bm.faces:
        part, mk = classify(f[lr], f[lb], f[lc], f.calc_center_median())
        if part:
            if mk == "glass":
                mk = "glass_" + part[len("glass_"):]
            parts.setdefault(part, []).append((f.index, mk))
    objs = {}
    for part, lst in sorted(parts.items()):
        pb = bm.copy(); pb.faces.ensure_lookup_table()
        keep = {i for i, _ in lst}
        keys = sorted({mk for _, mk in lst}, key=lambda m: MAT_ORDER.index(m) if m in MAT_ORDER else 99)
        for i, mk in lst:
            pb.faces[i].material_index = keys.index(mk)
        bmesh.ops.delete(pb, geom=[f for f in pb.faces if f.index not in keep], context="FACES")
        for lname in ("mm_region", "mm_band", "mm_col"):
            lay = pb.faces.layers.int.get(lname)
            if lay is not None:
                pb.faces.layers.int.remove(lay)
        box_uv(pb, 0.12)
        glass = part.startswith("glass_")
        lights = part.startswith(("headlight", "taillight"))
        coll = "MOM_glass" if glass else "MOM_body"
        mats = keys if (glass or lights) else keys + ["interior"] * len(keys)
        ob = mesh_obj(part, pb, coll, mats, 32)
        if not (glass or lights):
            s = ob.modifiers.new("panel", "SOLIDIFY")
            s.thickness = CFG["panel"]; s.offset = -1.0; s.use_even_offset = False; s.use_rim = True
            s.material_offset = len(keys); s.material_offset_rim = len(keys)
        objs[part] = ob
    bm.free(); bpy.data.meshes.remove(cutme)
    return objs


# =============================================================================== exterior details
def build_grille_and_emblem():
    P = half_profile(X0)
    z0, z1 = P[3][1], P[5][1]
    yh = 0.55 * P[4][0]

    def fx(y, z, back):
        f = abs(y) / max(1e-6, P[4][0])
        return X0 + CFG["end_sweep"][0] * f * f + dxz(z, True) + back
    bm = bmesh.new()
    t, d = 0.016, 0.024
    n = 6
    for s in (-1, 1):                                # diagonal lattice bars
        for i in range(-n, n + 1):
            pts = []
            for u in np.linspace(0, 1, 9):
                z = z0 + (z1 - z0) * u
                y = (i / n) * yh * 1.6 + s * (u - 0.5) * (z1 - z0) * 1.6
                pts.append((y, z))
            pts = [(y, z) for y, z in pts if abs(y) <= yh]
            if len(pts) < 2:
                continue
            for (ya, za), (yb, zb) in zip(pts, pts[1:]):
                c = Vector((fx((ya + yb) / 2, (za + zb) / 2, 0.03), (ya + yb) / 2, (za + zb) / 2))
                seg = Vector((0, yb - ya, zb - za))
                rot = Vector((0, 0, 1)).rotation_difference(seg.normalized()).to_matrix()
                box_bm((d, t, seg.length + t), c, rot=rot, bm=bm, mat=0)
    for z in (z0, z1):                               # chrome surround
        box_bm((0.03, 2 * yh + 0.04, 0.02), (fx(0, z, 0.02), 0, z), bm=bm, mat=0)
    for y in (-yh, yh):
        box_bm((0.03, 0.02, z1 - z0 + 0.04), (fx(y, (z0 + z1) / 2, 0.02), y, (z0 + z1) / 2), bm=bm, mat=0)
    box_bm((0.01, 2 * yh, z1 - z0), (fx(0, (z0 + z1) / 2, 0.10), 0, (z0 + z1) / 2), bm=bm, mat=1)   # backing
    grille = mesh_obj("grille_lattice", bm, "MOM_body", ["chrome", "trim"])

    # Emblem: badge + "M.O.M" lettering, facing forward (-X).
    zc = (z0 + z1) / 2; xc = fx(0, zc, 0.0) + 0.004
    cu = bpy.data.curves.new("emblem_text", "FONT")
    cu.body = "M.O.M"; cu.size = 0.068; cu.extrude = 0.004; cu.align_x = "CENTER"; cu.align_y = "CENTER"; cu.resolution_u = 2
    tob = bpy.data.objects.new("emblem_text", cu); bpy.context.scene.collection.objects.link(tob)
    bpy.context.view_layer.update()
    tme = bpy.data.meshes.new_from_object(tob.evaluated_get(bpy.context.evaluated_depsgraph_get()))
    bpy.data.objects.remove(tob, do_unlink=True); bpy.data.curves.remove(cu)
    bm = bmesh.new(); bm.from_mesh(tme); bpy.data.meshes.remove(tme)
    Rm = Matrix(((0, 0, -1), (-1, 0, 0), (0, 1, 0)))          # text +X -> world -Y, text +Z -> world -X
    bmesh.ops.transform(bm, matrix=Matrix.Translation((xc - 0.008, 0, zc)) @ Rm.to_4x4(), verts=bm.verts[:])
    cyl_bm(0.085, 0.012, (xc + 0.002, 0, zc), "X", 28, bm=bm, r2=0.085)
    bmesh.ops.scale(bm, vec=(1, 1.45, 1), space=Matrix.Translation((-xc, 0, -zc)), verts=[v for v in bm.verts if abs(v.co.x - (xc + 0.002)) < 0.0065])
    box_uv(bm, 0.12)
    em = mesh_obj("emblem_MOM", bm, "MOM_body", ["emblem"], 30)
    ems = bpy.data.objects.new("emblem_MOM_scratched", em.data)
    ems.material_slots[0].link = "OBJECT"; ems.material_slots[0].material = MAT["emblem_scratched"]
    COLL["MOM_states"].objects.link(ems)
    return grille, em, ems, (xc, zc, z0, z1, yh)


def build_wheels(rig_w):
    R, rr, tw = CFG["wheel_radius"], CFG["rim_radius"], CFG["tire_width"]
    seg = 32
    prof = [(rr, -0.46), (0.33 / 0.37 * R, -0.5), (0.36 / 0.37 * R, -0.46), (R, -0.32), (R, 0.32), (0.36 / 0.37 * R, 0.46), (0.33 / 0.37 * R, 0.5), (rr, 0.46)]
    bm = bmesh.new()
    rows = []
    for i in range(seg):
        a = 2 * math.pi * i / seg
        rows.append([bm.verts.new((r * math.cos(a), y * tw, r * math.sin(a))) for r, y in prof])
    for i in range(seg):
        A, B = rows[i], rows[(i + 1) % seg]
        for j in range(len(prof) - 1):
            bm.faces.new((A[j], A[j + 1], B[j + 1], B[j]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    tire_me_bm = bm
    rb = bmesh.new()
    cyl_bm(rr, tw * 0.8, (0, -0.06 * tw, 0), "Y", seg, bm=rb, mat=1)              # barrel; its outer cap is the dark wheel face
    ring_in, ring_out = [], []
    for i in range(seg):                                                         # polished lip
        a = 2 * math.pi * i / seg
        ring_in.append(rb.verts.new((rr * 0.84 * math.cos(a), tw * 0.42, rr * 0.84 * math.sin(a))))
        ring_out.append(rb.verts.new((rr * 1.01 * math.cos(a), tw * 0.40, rr * 1.01 * math.sin(a))))
    for i in range(seg):
        j = (i + 1) % seg
        rb.faces.new((ring_in[i], ring_in[j], ring_out[j], ring_out[i])).material_index = 0
    cyl_bm(0.07, 0.04, (0, tw * 0.40, 0), "Y", 16, bm=rb, mat=0)                  # hub
    for i in range(5):                                                           # spokes
        a = 2 * math.pi * i / 5
        c = Vector((math.cos(a) * rr * 0.47, tw * 0.40, math.sin(a) * rr * 0.47))
        box_bm((rr * 0.80, 0.03, 0.05), c, rot=Matrix.Rotation(-a, 3, "Y"), bm=rb, mat=0)
    bmesh.ops.recalc_face_normals(rb, faces=rb.faces[:])
    tire_me = bpy.data.meshes.new("tire"); tire_me_bm.normal_update(); tire_me_bm.to_mesh(tire_me); tire_me_bm.free()
    tire_me.materials.append(MAT["tire"]); tire_me.shade_smooth(); tire_me.set_sharp_from_angle(angle=math.radians(40))
    rim_me = bpy.data.meshes.new("rim"); rb.normal_update(); rb.to_mesh(rim_me); rb.free()
    rim_me.materials.append(MAT["rim"]); rim_me.materials.append(MAT["trim"])
    nodes = {}
    for name, x, s in (("FL", -XA, -1), ("FR", -XA, 1), ("RL", XA, -1), ("RR", XA, 1)):
        hub = empty("wheel_" + name, "MOM_rigs", (x, s * CFG["track_half"], R), 0.25, "CIRCLE")
        attach(hub, rig_w)
        spin = pivot("wheel_%s_spin" % name, hub, 0.2)
        for kind, me in (("tire", tire_me), ("rim", rim_me)):
            ob = bpy.data.objects.new("%s_%s" % (kind, name), me)
            COLL["MOM_body"].objects.link(ob)
            ob.parent = spin
            ob.rotation_euler = (0, 0, math.pi if s < 0 else 0)
        nodes[name] = (hub, spin)
        if x < 0:
            drive(hub, "rotation_euler", "a*%.7f" % DEG, {"a": (rig_w, '["steer"]')}, 2)
        drive(spin, "rotation_euler", "-a*%.7f" % DEG, {"a": (rig_w, '["spin"]')}, 1)
    return nodes


def build_mirrors_and_rails():
    out = {}
    for S, s in (("L", -1), ("R", 1)):
        x = XFD + 0.14; z = 1.0
        bm = bmesh.new()
        box_bm((0.10, 0.20, 0.11), (x, s * 1.03, z), 0.025, 2, bm=bm, mat=0)
        box_bm((0.05, 0.12, 0.03), (x - 0.01, s * 0.94, z - 0.03), 0.008, 1, bm=bm, mat=0)
        box_bm((0.004, 0.17, 0.085), (x + 0.051, s * 1.03, z), bm=bm, mat=1)
        box_uv(bm, 0.12)
        out["mirror_" + S] = mesh_obj("mirror_" + S, bm, "MOM_body", ["carbon", "mirror"], 35)
    top = CFG["height"]
    for S, s in (("L", -1), ("R", 1)):
        y = s * 0.65
        bm = bmesh.new()
        xa, xb = XWT + 0.15, XRE - 0.18
        for xf in (xa + 0.05, (xa + xb) / 2, xb - 0.05):
            zr = roof_z(xf) + crown(xf) * (1 - (0.65 / CFG["top_half"]) ** 2)
            box_bm((0.08, 0.04, top - 0.04 - zr + 0.01), (xf, y, (zr + top - 0.04) / 2), 0.008, 1, bm=bm)
        box_bm((xb - xa, 0.035, 0.045), ((xa + xb) / 2, y, top - 0.0225), 0.01, 2, bm=bm)
        box_uv(bm, 0.2)
        out["roof_rail_" + S] = mesh_obj("roof_rail_" + S, bm, "MOM_body", ["rail"], 35)
    return out


# =============================================================================== interior
def seat_back_bm(pivot_xz, y0, y1, h, t, recline, bm, mat, headrests=()):
    """Seatback in the pivot frame: front face on the pivot line, top leaning back (+X) by `recline` deg."""
    R = Matrix.Rotation(recline * DEG, 3, "Y")
    px, pz = pivot_xz
    c = Vector((px, (y0 + y1) / 2, pz)) + R @ Vector((t / 2, 0, h / 2))
    box_bm((t, y1 - y0, h), c, 0.03, 2, rot=R, bm=bm, mat=mat)
    for yc in headrests:
        c = Vector((px, yc, pz)) + R @ Vector((t / 2, 0, h + 0.11))
        box_bm((0.09, 0.26, 0.18), c, 0.03, 2, rot=R, bm=bm, mat=mat)
    return R


def build_interior(objs):
    I = "MOM_interior"
    fz = CFG["floor_z"]
    # Floor, dash, console.
    multi_obj("cabin_floor", I, [((XRD + 1.0, 1.76, 0.03), ((XRD - 1.0) / 2, 0, fz - 0.015), "carpet", 0, None),
                                 ((0.36, 1.28, 0.03), (XRD + 0.16, 0, fz - 0.015), "carpet", 0, None)], ["carpet"], None)
    prof = [(-1.13, 0.86), (-0.95, 0.70), (-0.88, 0.48), (-0.80, 0.50), (-0.74, 0.62), (-0.68, 0.80), (-0.70, 0.98), (-0.82, 1.02), (-1.08, 0.99), (-1.14, 0.95)]
    notch = prof[:5] + [(-0.90, 0.62), (-0.88, 0.80)] + prof[5:]
    mats = ["dash", "trim"]
    prism("dashboard", I, prof, -0.86, 0.22, mats)
    em = ["dash"] * 4 + ["trim", "trim", "trim"] + ["dash"] * 5
    prism("dashboard_glovebox", I, notch, 0.22, 0.62, mats, edge_mats=em)
    prism("dashboard_R", I, prof, 0.62, 0.86, mats)
    multi_obj("centre_console", I, [((1.06, 0.26, 0.36), (-0.23, 0, fz + 0.18), "dash", 0.03, None),
                                    ((0.34, 0.24, 0.05), (0.13, 0, fz + 0.385), "leather_dark", 0.02, None)], ["dash", "leather_dark"])
    # Seats.
    fs, rs = CFG["front_seat"], CFG["rear_seat"]
    seat_objs = {}
    for name, s in (("seat_driver", -1), ("seat_front_pass", 1)):
        y = s * fs["y"]; cx0, cx1 = fs["cushion_x"]
        bm = bmesh.new()
        box_bm((cx1 - cx0, 0.50, 0.13), ((cx0 + cx1) / 2, y, fs["top_z"] - 0.065), 0.035, 2, bm=bm)
        box_bm((0.38, 0.36, fs["top_z"] - 0.13 - fz), ((cx0 + cx1) / 2 + 0.02, y, (fz + fs["top_z"] - 0.13) / 2), 0.01, 1, bm=bm, mat=1)
        seat_back_bm((cx1, fs["top_z"]), y - 0.25, y + 0.25, fs["back_h"], 0.10, fs["recline"], bm, 0, headrests=(y,))
        box_uv(bm, 0.25)
        seat_objs[name] = mesh_obj(name, bm, I, ["leather", "dash"], 40)
    cx0, cx1 = rs["cushion_x"]; hw = rs["half"]
    bm = bmesh.new()
    box_bm((cx1 - cx0, 2 * hw, 0.14), ((cx0 + cx1) / 2, 0, rs["top_z"] - 0.07), 0.035, 2, bm=bm)
    box_bm((cx1 - cx0 - 0.04, 2 * hw - 0.04, rs["top_z"] - 0.14 - fz), ((cx0 + cx1) / 2, 0, (fz + rs["top_z"] - 0.14) / 2), 0, 1, bm=bm, mat=1)
    box_uv(bm, 0.25)
    cushion = mesh_obj("seat_rear_cushion", bm, I, ["leather", "dash"], 40)

    # Steering: column fixed, wheel on its own pivot along the column axis.
    hx, hz = CFG["steering_hub"]; bx, bz = CFG["steering_base"]; sy = -fs["y"]
    col_dir = Vector((hx - bx, 0, hz - bz)).normalized()
    q = col_dir.to_track_quat("Z", "Y")
    M = Matrix.Translation((hx, sy, hz)) @ q.to_matrix().to_4x4()
    bm = bmesh.new()
    cyl_bm(0.035, (Vector((hx, 0, hz)) - Vector((bx, 0, bz))).length, (0, 0, 0), "Z", 12, bm=bm)
    bmesh.ops.transform(bm, matrix=Matrix.Translation(((hx + bx) / 2, sy, (hz + bz) / 2)) @ q.to_matrix().to_4x4(), verts=bm.verts[:])
    column = mesh_obj("steering_column", bm, I, ["dash"], 30)
    r_st = rig("rig_steering", None, [("angle", 0.0, -CFG["steering_max"], CFG["steering_max"], "Steering wheel turn, degrees (+ = left / counter-clockwise from the driver)")],
               "Steering wheel rotation about the column", matrix=M)
    p_st = pivot("pivot_steering", r_st)
    drive(p_st, "rotation_euler", "a*%.7f" % DEG, {"a": (r_st, '["angle"]')}, 2)
    bm = bmesh.new()
    Rr, rr = CFG["steering_radius"], 0.017
    ring = []
    nu, nv = 28, 6
    for i in range(nu):
        a = 2 * math.pi * i / nu
        ring.append([bm.verts.new(((Rr + rr * math.cos(b)) * math.cos(a), (Rr + rr * math.cos(b)) * math.sin(a), rr * math.sin(b)))
                     for b in [2 * math.pi * j / nv for j in range(nv)]])
    for i in range(nu):
        for j in range(nv):
            bm.faces.new((ring[i][j], ring[(i + 1) % nu][j], ring[(i + 1) % nu][(j + 1) % nv], ring[i][(j + 1) % nv]))
    cyl_bm(0.06, 0.05, (0, 0, 0.0), "Z", 16, bm=bm)
    for a in (0, math.pi, 1.5 * math.pi):
        c = Vector((math.cos(a), math.sin(a), 0)) * (Rr / 2 + 0.03)
        box_bm((Rr - 0.04, 0.035, 0.015), c, rot=Matrix.Rotation(a, 3, "Z"), bm=bm)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    wheel = mesh_obj("steering_wheel", bm, I, ["leather_dark"], 40)
    wheel.parent = p_st
    # Pedals.
    multi_obj("pedals", I, [((0.03, 0.08, 0.16), (-0.96, sy + 0.10, fz + 0.14), "steel", 0.01, Matrix.Rotation(-25 * DEG, 3, "Y")),
                            ((0.03, 0.10, 0.10), (-0.92, sy - 0.08, fz + 0.18), "steel", 0.01, Matrix.Rotation(-25 * DEG, 3, "Y"))], ["steel"])
    # Screens (flat UVs for video).
    quad_screen("screen_console", I, (-0.69, 0.0, 1.10), (0, 1, 0), (-math.sin(12 * DEG), 0, math.cos(12 * DEG)), 0.34, 0.21, "screen_console")
    box_obj("screen_console_housing", I, (0.02, 0.36, 0.23), (-0.70 - 0.012, 0.0, 1.10), "dash", 0.005, Matrix.Rotation(-12 * DEG, 3, "Y"))
    quad_screen("screen_dash", I, (-0.745, sy, 1.07), (0, 1, 0), (-math.sin(10 * DEG), 0, math.cos(10 * DEG)), 0.26, 0.09, "screen_dash")
    box_obj("screen_dash_housing", I, (0.02, 0.28, 0.11), (-0.757, sy, 1.07), "dash", 0.005, Matrix.Rotation(-10 * DEG, 3, "Y"))
    for S, s in (("L", -1), ("R", 1)):
        R = Matrix.Rotation(fs["recline"] * DEG, 3, "Y")
        c = Vector((fs["cushion_x"][1], s * fs["y"], fs["top_z"])) + R @ Vector((0.05 + 0.047, 0, fs["back_h"] + 0.11))
        quad_screen("screen_headrest_" + S, I, c, (0, 1, 0), R @ Vector((0, 0, 1)), 0.20, 0.12, "screen_headrest")
    # Interior lights.
    led = box_obj("led_strip_dash", I, (0.012, 1.66, 0.012), (-0.705, 0, 0.975), "led_strip")
    zdome = roof_z(-0.15) + crown(-0.15) - 0.04
    dome = box_obj("dome_light", I, (0.10, 0.18, 0.02), (-0.15, 0, zdome), "dome", 0.006)
    multi_obj("rearview_mirror", I, [((0.03, 0.24, 0.07), (-0.30, 0, 1.44), "dash", 0.012, None),
                                     ((0.02, 0.02, 0.10), (-0.32, 0, 1.51), "dash", 0, None)], ["dash"])
    return {"seats": seat_objs, "cushion": cushion, "led_dash": led, "dome": dome, "column": column}


def build_belts(rear_pivots):
    """Belts drape over the empty seats. Front belts are fixed; rear belts ride their seatback when it folds."""
    fs, rs = CFG["front_seat"], CFG["rear_seat"]
    out = []
    for name, s in (("belt_driver", -1), ("belt_front_pass", 1)):
        y = s * fs["y"]; bx = fs["cushion_x"][1]; tz = fs["top_z"]
        bm = bmesh.new()
        ribbon_bm([(0.30, s * 0.84, 1.22), (bx + 0.16, y + s * 0.20, 1.12), (bx + 0.08, y + s * 0.02, 0.94), (bx + 0.02, y - s * 0.20, tz + 0.04)], 0.045, (1, 0, 0), bm=bm)
        ribbon_bm([(bx + 0.02, y + s * 0.26, tz + 0.03), (bx - 0.04, y, tz + 0.05), (bx + 0.02, y - s * 0.20, tz + 0.04)], 0.045, (0, 0, 1), bm=bm)
        box_bm((0.03, 0.03, 0.07), (bx + 0.02, y - s * 0.24, tz + 0.02), 0.005, 1, bm=bm, mat=1)
        out.append(mesh_obj(name, bm, "MOM_interior", ["trim", "steel"]))
    tz = rs["top_z"]; bx = rs["cushion_x"][1]
    for name, y, piv in (("belt_rear_L", -rs["y"], "60"), ("belt_rear_C", 0.0, "60"), ("belt_rear_R", rs["y"], "40")):
        bm = bmesh.new()
        s = -1 if y < 0 else 1
        top = (bx + 0.24, y + (s * 0.22 if y else 0.0), 1.24)
        ribbon_bm([top, (bx + 0.10, y + (s * 0.14 if y else 0.12), 1.00), (bx + 0.03, y - (s * 0.16 if y else -0.16), tz + 0.05)], 0.045, (1, 0, 0), bm=bm)
        ribbon_bm([(bx + 0.02, y + 0.24, tz + 0.03), (bx - 0.03, y, tz + 0.05), (bx + 0.02, y - 0.24, tz + 0.03)], 0.045, (0, 0, 1), bm=bm)
        box_bm((0.03, 0.03, 0.07), (bx + 0.02, y - 0.27, tz + 0.02), 0.005, 1, bm=bm, mat=1)
        ob = mesh_obj(name, bm, "MOM_interior", ["trim", "steel"])
        attach(ob, rear_pivots[piv])
        out.append(ob)
    return out


# =============================================================================== under the skin
def build_engine_bay():
    B = "MOM_body"
    fz = 0.42
    x0, x1, hy = X0 + 0.18, XCOWL - 0.03, CFG["well_inner_y"] - 0.04
    top = 0.86
    bm = bmesh.new()
    vs = [bm.verts.new(v) for v in ((x0, -hy, fz), (x1, -hy, fz), (x1, hy, fz), (x0, hy, fz),
                                    (x0, -hy, top), (x1, -hy, top), (x1, hy, top), (x0, hy, top))]
    for f in ((0, 1, 2, 3), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)):
        bm.faces.new([vs[i] for i in f])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bmesh.ops.reverse_faces(bm, faces=bm.faces[:])          # we look at it from inside
    box_uv(bm, 0.3)
    tub = mesh_obj("engine_bay_tub", bm, B, ["engine"])
    bx0, bx1 = x0 + 0.10, x0 + 0.62
    batt = box_obj("battery_front", B, (bx1 - bx0, 0.90, 0.20), ((bx0 + bx1) / 2, 0, fz + 0.10), "engine", 0.01)
    bm = bmesh.new()
    box_bm((bx1 - bx0 - 0.04, 0.86, 0.012), ((bx0 + bx1) / 2, 0, fz + 0.206), bm=bm)
    planar_uv(bm, (0, 1, 0), (-1, 0, 0))
    panel = mesh_obj("battery_panel_front", bm, B, ["battery_panel"])
    multi_obj("drive_unit_front", B, [((0.30, 0.60, 0.22), (-XA + 0.05, 0, fz + 0.11), "engine", 0.03, None),
                                      ((0.14, 0.18, 0.12), (bx1 + 0.12, 0.35, fz + 0.26), "engine", 0.02, None)], ["engine"])
    for S, s in (("L", -1), ("R", 1)):
        bm = cyl_bm(0.09, 0.40, (-XA, s * (hy - 0.06), 0.66), "Z", 14)
        box_uv(bm, 0.3)
        mesh_obj("strut_tower_" + S, bm, B, ["engine"])
    return {"tub": tub, "battery": batt, "panel": panel}


def build_trunk(rig_cover):
    I = "MOM_interior"
    rs = CFG["rear_seat"]
    x0 = rs["cushion_x"][1] + 0.12; x1 = X1 - 0.12; hw = rs["half"]; fz = 0.36; top = 0.64
    bm = bmesh.new()
    vs = [bm.verts.new(v) for v in ((x0, -hw, fz), (x1, -hw, fz), (x1, hw, fz), (x0, hw, fz),
                                    (x0, -hw, top), (x1, -hw, top), (x1, hw, top), (x0, hw, top))]
    for f in ((0, 1, 2, 3), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)):
        bm.faces.new([vs[i] for i in f])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:]); bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
    box_uv(bm, 0.3)
    mesh_obj("trunk_tub", bm, I, ["engine"])
    for S, s in (("L", -1), ("R", 1)):
        box_obj("battery_shield_" + S, I, (x1 - x0 - 0.06, 0.30, 0.01), ((x0 + x1) / 2, s * (hw - 0.17), top - 0.04), "shield", 0.004)
    box_obj("battery_rear", I, (x1 - x0 - 0.30, 0.56, 0.20), ((x0 + x1) / 2, 0, fz + 0.10), "engine", 0.01)
    bm = bmesh.new()
    box_bm((x1 - x0 - 0.34, 0.52, 0.012), ((x0 + x1) / 2, 0, fz + 0.206), bm=bm)
    planar_uv(bm, (0, 1, 0), (-1, 0, 0))
    mesh_obj("battery_panel_rear", bm, I, ["battery_panel"])
    r = rig("rig_trunk_floor", (x0, 0, top), [("lift", 0.0, 0.0, CFG["trunk_floor_open"], "Trunk floor upholstery lift, degrees (hinged at the seatback end)"),
                                               ("remove", 0, 0, 1, "1 = upholstery lifted out completely")],
            "Trunk floor upholstery: hinges up / lifts away to show the battery shields and the rear battery")
    p = pivot("pivot_trunk_floor", r)
    drive(p, "rotation_euler", "-a*%.7f" % DEG, {"a": (r, '["lift"]')}, 1)
    up = box_obj("trunk_floor_upholstery", I, (x1 - x0, 2 * hw, 0.02), ((x0 + x1) / 2, 0, top + 0.01), "carpet")
    attach(up, p)
    hide_when(up, "rm", {"rm": (r, '["remove"]')})
    # Trunk side trim; the left one carries the tire-iron cavity over the left rear wheel well.
    zt0, zt1 = top, 1.05
    for S, s in (("L", -1), ("R", 1)):
        y = s * (hw + 0.03)
        if s > 0:
            box_obj("trunk_side_R", I, (x1 - x0, 0.06, zt1 - zt0), ((x0 + x1) / 2, y, (zt0 + zt1) / 2), "interior")
            continue
        cx0, cx1, cz0, cz1 = XA + 0.05, XA + 0.40, 0.84, 0.98
        bm = bmesh.new()
        for (a0, a1, b0, b1) in ((x0, cx0, zt0, zt1), (cx1, x1, zt0, zt1), (cx0, cx1, zt0, cz0), (cx0, cx1, cz1, zt1)):
            box_bm((a1 - a0, 0.06, b1 - b0), ((a0 + a1) / 2, y, (b0 + b1) / 2), bm=bm)
        box_uv(bm, 0.3)
        mesh_obj("trunk_side_L", bm, I, ["interior"])
        bm = bmesh.new()
        yi, yo = y + 0.03, y - 0.12
        vs = [bm.verts.new(v) for v in ((cx0, yo, cz0), (cx1, yo, cz0), (cx1, yo, cz1), (cx0, yo, cz1),
                                        (cx0, yi, cz0), (cx1, yi, cz0), (cx1, yi, cz1), (cx0, yi, cz1))]
        for f in ((0, 1, 2, 3), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)):
            bm.faces.new([vs[i] for i in f])
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:]); bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
        mesh_obj("tire_iron_cavity", bm, I, ["trim"])
        bm = bmesh.new()
        cyl_bm(0.011, 0.28, ((cx0 + cx1) / 2, y - 0.05, (cz0 + cz1) / 2), "X", 8, bm=bm)
        cyl_bm(0.016, 0.06, (cx1 - 0.04, y - 0.05, (cz0 + cz1) / 2 + 0.03), "Z", 8, bm=bm)
        mesh_obj("tire_iron", bm, I, ["steel"])
        cov = box_obj("cover_tire_iron", I, (cx1 - cx0 + 0.01, 0.008, cz1 - cz0 + 0.01), ((cx0 + cx1) / 2, yi + 0.004, (cz0 + cz1) / 2), "interior")
        rig_cover.location = ((cx0 + cx1) / 2, yi, (cz0 + cz1) / 2)
        hide_when(cov, "rm", {"rm": (rig_cover, '["remove"]')})


# =============================================================================== states: crumpled hood, decals, burn glow
def offset_copy(name, src, dist, coll, mat, uv_axes):
    bm = bmesh.new(); bm.from_mesh(src.data)
    bm.normal_update()
    for v in bm.verts:
        v.co += v.normal * dist
    for f in bm.faces:
        f.material_index = 0
    planar_uv(bm, *uv_axes)
    me = bpy.data.meshes.new(name); bm.to_mesh(me); bm.free()
    me.materials.append(MAT[mat])
    ob = bpy.data.objects.new(name, me)
    COLL[coll].objects.link(ob)
    ob.parent = src.parent; ob.matrix_parent_inverse = Matrix.Identity(4); ob.matrix_basis = src.matrix_basis.copy()
    return ob


def crumple_hood(hood):
    bm = bmesh.new(); bm.from_mesh(hood.data)
    bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=2, use_grid_fill=True)
    rnd = random.Random(11)
    # The hood mesh lives in its pivot's frame (pivot at the cowl hinge): local -X runs to the nose.
    xs = [v.co.x for v in bm.verts]
    xmin, xmax = min(xs), max(xs)
    for v in bm.verts:
        t = (v.co.x - xmin) / (xmax - xmin)         # 0 nose .. 1 hinge
        ridge = math.exp(-((t - 0.42) / 0.10) ** 2)
        side = 1 - 0.35 * abs(v.co.y) / CFG["hood_half"]
        v.co.z += 0.11 * ridge * side + rnd.uniform(-0.012, 0.012)
        if t < 0.42:
            v.co.x += 0.10 * (0.42 - t) / 0.42
            v.co.z -= 0.05 * (0.42 - t) / 0.42
    me = bpy.data.meshes.new("hood_crumpled"); bm.to_mesh(me); bm.free()
    for m in hood.data.materials:
        me.materials.append(m)
    me.shade_smooth(); me.set_sharp_from_angle(angle=math.radians(50))
    ob = bpy.data.objects.new("hood_crumpled", me)
    COLL["state_hood_crumpled"].objects.link(ob)
    s = ob.modifiers.new("panel", "SOLIDIFY")
    src = hood.modifiers["panel"]
    s.thickness = src.thickness; s.offset = -1; s.use_rim = True; s.material_offset = src.material_offset; s.material_offset_rim = src.material_offset_rim
    ob.parent = hood.parent; ob.matrix_parent_inverse = Matrix.Identity(4)
    return ob


# =============================================================================== helpers
def look_matrix(pos, target=None, direction=None, up=(0, 0, 1)):
    d = (Vector(target) - Vector(pos)) if target is not None else Vector(direction)
    d.normalize()
    if abs(d.dot(Vector(up))) > 0.99:
        z = -d; y = Vector((-1, 0, 0)); x = y.cross(z)
        M = Matrix((x, y, z)).transposed().to_4x4()
    else:
        M = d.to_track_quat("-Z", "Y").to_matrix().to_4x4()
    M.translation = Vector(pos)
    return M


def build_marks_and_mounts():
    fs, rs = CFG["front_seat"], CFG["rear_seat"]
    ex, ez = CFG["eye_front"]; rx, rz = CFG["eye_rear"]
    marks = [("mark_driver", (ex, -fs["y"], ez), "Driver seat"), ("mark_front_pass", (ex, fs["y"], ez), "Front passenger seat"),
             ("mark_rear_L", (rx, -rs["y"], rz), "Rear left (driver side)"), ("mark_rear_C", (rx, 0, rz), "Rear centre"),
             ("mark_rear_R", (rx, rs["y"], rz), "Rear right (passenger side)")]
    for name, p, d in marks:
        m = empty(name, "MOM_helpers", p, 0.07, "SPHERE")
        m["seat"] = d; m["eye_height_m"] = round(p[2], 3); m["faces"] = "-X (forward)"
        REG["marks"].append((name, d, tuple(round(v, 3) for v in p)))
    hz = roof_z(XCOWL - 0.35) + crown(XCOWL - 0.35)
    mounts = [
        ("mount_hood", (XCOWL - 0.35, 0, hz + 0.18), (0.20, 0, 1.15), None, "Hood mount, looking back through the windshield at both front seats"),
        ("mount_window_pass", (0.15, 1.30, 1.25), (0.15, -0.40, 1.22), None, "Outside the passenger window, looking in"),
        ("mount_window_driver", (0.15, -1.30, 1.25), (0.15, 0.40, 1.22), None, "Outside the driver window, looking in"),
        ("mount_rear_centre", (1.30, 0, 1.30), (-1.0, 0, 1.15), None, "Rear centre, looking forward through the cabin"),
        ("mount_roof", (0.55, 0, 2.15), None, (0, 0, -1), "Above the glass roof, looking straight down (nose to the top of frame)"),
        ("mount_trunk_folded", (X1 - 0.25, 0, 0.95), (-1.0, 0, 0.85), None, "In the trunk looking forward (fold the rear seats first)"),
    ]
    for name, p, tgt, dirn, d in mounts:
        M = look_matrix(p, tgt, dirn)
        m = empty(name, "MOM_helpers", size=0.15, kind="ARROWS", matrix=M)
        m["looks"] = "local -Z, up = local +Y (camera convention)"
        REG["mounts"].append((name, d, tuple(round(v, 3) for v in p)))
    strap = empty("strap_roof_cargo", "MOM_helpers", ((XWT + XRE) / 2, 0, CFG["height"]), 0.2, "CUBE")
    strap["use"] = "Centre of the roof rails: strap point for the cargo prop"
    REG["helpers"].append(("strap_roof_cargo", "Centre of the roof rails, top of the rails: where the strapped-down prop sits"))


def world_verts(objs):
    dg = bpy.context.evaluated_depsgraph_get()
    pts = []
    for ob in objs:
        if ob.type != "MESH":
            continue
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        mw = ev.matrix_world
        pts += [mw @ v.co for v in me.vertices]
        ev.to_mesh_clear()
    return pts


def outline_obj(name, pts2d, mat, z=0.003, w=0.03):
    idx = geometry.convex_hull_2d(pts2d)
    hull = [Vector((pts2d[i][0], pts2d[i][1])) for i in idx]
    n = len(hull)
    bm = bmesh.new()
    rows = []
    for i in range(n):
        p, a, b = hull[i], hull[i - 1], hull[(i + 1) % n]
        e0 = (p - a).normalized(); e1 = (b - p).normalized()
        n0 = Vector((e0.y, -e0.x)); n1 = Vector((e1.y, -e1.x))
        nm = (n0 + n1).normalized()
        k = w / 2 / max(0.3, nm.dot(n0))
        rows.append((bm.verts.new((p.x - nm.x * k, p.y - nm.y * k, z)), bm.verts.new((p.x + nm.x * k, p.y + nm.y * k, z))))
    for i in range(n):
        a0, a1 = rows[i]; b0, b1 = rows[(i + 1) % n]
        bm.faces.new((a0, a1, b1, b0))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    for f in bm.faces:
        if f.normal.z < 0:
            f.normal_flip()
    ob = mesh_obj(name, bm, "MOM_helpers", [mat])
    xs = [p.x for p in hull]; ys = [p.y for p in hull]
    ob["length_m"] = round(max(xs) - min(xs), 3); ob["width_m"] = round(max(ys) - min(ys), 3)
    return ob


# =============================================================================== export, report, previews
def eval_scene():
    """Re-run the drivers. Custom properties set from Python don't tag anything, so tag the controls."""
    sc = bpy.context.scene
    for ob in sc.objects:
        if ob.type == "EMPTY" and ob.keys():
            ob.update_tag()
    bpy.context.view_layer.update()
    sc.frame_set(sc.frame_current)


def is_shown(ob):
    return not ob.hide_viewport and all(not c.hide_viewport for c in ob.users_collection)


def export_objects(include_helpers=False, only_helpers=False):
    out = []
    for ob in bpy.context.scene.objects:
        if not is_shown(ob):
            continue
        helper = COLL["MOM_helpers"] in ob.users_collection
        if only_helpers:
            if helper:
                out.append(ob)
            continue
        if helper and ob.type == "MESH" and not include_helpers:
            continue
        if ob.type in ("MESH", "EMPTY"):
            out.append(ob)
    return out


def gltf_export(path, objs):
    bpy.ops.object.select_all(action="DESELECT")
    for ob in objs:
        try:
            ob.select_set(True)
        except RuntimeError:
            pass
    opts = dict(filepath=path, export_format="GLB", use_selection=True, export_apply=True, export_extras=True,
                export_yup=True, export_cameras=False, export_lights=False, export_animations=False,
                export_texcoords=True, export_normals=True, export_materials="EXPORT", export_image_format="AUTO")
    known = bpy.ops.export_scene.gltf.get_rna_type().properties.keys()
    bpy.ops.export_scene.gltf(**{k: v for k, v in opts.items() if k in known})


def tri_count(objs):
    dg = bpy.context.evaluated_depsgraph_get()
    total, per = 0, {}
    for ob in objs:
        if ob.type != "MESH":
            continue
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        me.calc_loop_triangles()
        n = len(me.loop_triangles)
        ev.to_mesh_clear()
        total += n
        per[ob.name] = n
    return total, per


def set_state(state_ctl, name):
    for s in STATES:
        state_ctl[s] = 1 if s == name else 0
    eval_scene()


def bounds(objs):
    pts = world_verts(objs)
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return lo, hi


def render_previews(out_dir, footprints):
    sc = bpy.context.scene
    prev = bpy.data.collections.new("_preview"); sc.collection.children.link(prev)
    for eng in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
        try:
            sc.render.engine = eng
            break
        except TypeError:
            continue
    try:
        sc.eevee.taa_render_samples = 32
    except Exception:
        pass
    sc.render.resolution_x, sc.render.resolution_y = 1280, 720
    sc.render.image_settings.file_format = "PNG"
    world = bpy.data.worlds.new("preview_world")
    try:
        world.use_nodes = True
    except Exception:
        pass
    world.color = (0.32, 0.34, 0.37)
    if world.node_tree:
        bg = next(n for n in world.node_tree.nodes if n.type == "BACKGROUND")
        bg.inputs[0].default_value = (0.32, 0.34, 0.37, 1); bg.inputs[1].default_value = 1.0
    sc.world = world
    gm = bpy.data.materials.new("preview_ground")
    gp = principled(gm); gp.inputs["Base Color"].default_value = (0.09, 0.09, 0.1, 1); gp.inputs["Roughness"].default_value = 0.6
    bm = bmesh.new(); bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=15)
    gme = bpy.data.meshes.new("preview_ground"); bm.to_mesh(gme); bm.free(); gme.materials.append(gm)
    ground = bpy.data.objects.new("preview_ground", gme); prev.objects.link(ground)
    sun = bpy.data.objects.new("preview_sun", bpy.data.lights.new("preview_sun", "SUN"))
    sun.data.energy = 3.5; sun.data.angle = 0.2; sun.rotation_euler = (50 * DEG, 10 * DEG, 35 * DEG); prev.objects.link(sun)
    cam = bpy.data.objects.new("preview_cam", bpy.data.cameras.new("preview_cam")); prev.objects.link(cam)
    sc.camera = cam
    helpers_hidden = [ob for ob in COLL["MOM_helpers"].objects if ob.type == "MESH"]
    for ob in helpers_hidden:
        ob.hide_render = True
    os.makedirs(os.path.join(out_dir, "previews"), exist_ok=True)
    shots = [("ext_front_left", (-5.6, -4.8, 1.9)), ("ext_front_right", (-5.6, 4.8, 1.9)),
             ("ext_rear_left", (5.6, -4.8, 1.9)), ("ext_rear_right", (5.6, 4.8, 1.9))]
    cam.data.type = "PERSP"; cam.data.lens = 40
    for name, p in shots:
        cam.matrix_world = look_matrix(p, (0, 0, 0.75))
        sc.render.filepath = os.path.join(out_dir, "previews", name + ".png")
        bpy.ops.render.render(write_still=True)
        log("rendered", name)
    cam.matrix_world = bpy.data.objects["mount_rear_centre"].matrix_world.copy()
    cam.data.lens = 14
    sc.render.filepath = os.path.join(out_dir, "previews", "interior_rear_centre.png")
    bpy.ops.render.render(write_still=True)
    log("rendered interior")
    for ob in footprints:
        ob.hide_render = False
    cam.data.type = "ORTHO"; cam.data.ortho_scale = 7.2
    cam.matrix_world = Matrix.Translation((0, 0, 12))
    sc.render.resolution_x, sc.render.resolution_y = 1280, 960
    sc.render.filepath = os.path.join(out_dir, "previews", "top_footprint.png")
    bpy.ops.render.render(write_still=True)
    log("rendered top")

    # Checks: every damage state, then every rig at full travel.
    for ob in footprints:
        ob.hide_render = True
    os.makedirs(os.path.join(out_dir, "previews", "checks"), exist_ok=True)
    sc.render.resolution_x, sc.render.resolution_y = 960, 540
    cam.data.type = "PERSP"; cam.data.lens = 40
    st = bpy.data.objects["MOM_state"]
    for s in STATES[1:]:
        set_state(st, s)
        cam.matrix_world = look_matrix((-5.0, -4.2, 2.6), (0, 0, 0.7))
        sc.render.filepath = os.path.join(out_dir, "previews", "checks", "state_%s.png" % s)
        bpy.ops.render.render(write_still=True)
    set_state(st, "clean")
    cam.data.type = "ORTHO"; cam.data.ortho_scale = 5.4
    cam.matrix_world = look_matrix((0, -8, 0.84), (0, 0, 0.84))
    sc.render.filepath = os.path.join(out_dir, "previews", "checks", "side_left_ortho.png")
    bpy.ops.render.render(write_still=True)
    cam.data.type = "PERSP"
    O = bpy.data.objects
    full = [("rig_doors_FL", "open", CFG["door_open"]), ("rig_doors_FR", "open", CFG["door_open"]), ("rig_doors_RL", "open", CFG["door_open"]),
            ("rig_doors_RR", "open", CFG["door_open"]), ("rig_hood", "open", CFG["hood_open"]), ("rig_tailgate", "open", CFG["tailgate_open"]),
            ("rig_rear_seats_fold", "fold_60", 1.0), ("rig_food_tray", "extend", CFG["tray_reach"]), ("rig_glovebox", "open", CFG["glovebox_open"]),
            ("rig_trunk_floor", "lift", 60.0), ("rig_wheels", "steer", 25.0), ("rig_steering", "angle", 180.0), ("rig_tire_iron_cover", "remove", 1),
            ("prop_tint_rear_L", "tint", 1.0), ("prop_tint_quarter_L", "emission", 3.0)]
    for n, p, v in full:
        O[n][p] = type(O[n][p])(v)
    eval_scene()
    for name, pos, tgt in (("rigs_open_front_left", (-5.0, -4.6, 2.8), (0, 0, 0.7)), ("rigs_open_rear_right", (5.4, 4.4, 2.8), (0.3, 0, 0.7)),
                           ("rigs_open_cabin_top", (0.2, -0.6, 4.2), (0.25, 0, 0.6))):
        cam.matrix_world = look_matrix(pos, tgt)
        sc.render.filepath = os.path.join(out_dir, "previews", "checks", name + ".png")
        bpy.ops.render.render(write_still=True)
    for n, p, v in full:
        O[n][p] = type(O[n][p])(0)
    eval_scene()
    log("rendered checks")


# =============================================================================== main build
def build(args):
    global TEX_DIR
    out = os.path.abspath(args.out)
    TEX_DIR = os.path.join(out, "textures")
    os.makedirs(TEX_DIR, exist_ok=True)
    reset_scene()
    make_collections()
    T = build_textures()
    build_materials(T)
    log("materials + textures")

    # ---- state + global controls
    st = empty("MOM_state", "MOM_states", (0, 0, CFG["height"] + 0.4), 0.3, "CUBE")
    for s in STATES:
        add_prop(st, s, 1 if s == "clean" else 0, 0, 1,
                 "Master toggle for the '%s' state (clean = 1 overrides every damage layer)" % s if s == "clean" else "Master toggle for the '%s' state" % s)
    V = {"k": (st, '["clean"]'), "b": (st, '["bloodied"]'), "c": (st, '["hood_crumpled"]'), "o": (st, '["hood_off_windshield_out"]'), "u": (st, '["burning"]')}

    # ---- body
    parts = build_body()
    log("body panels:", ", ".join(sorted(parts)))
    grille, emblem, emblem_s, gi = build_grille_and_emblem()
    bits = build_mirrors_and_rails()
    bay = build_engine_bay()

    # ---- hinged / removable panels
    def door_rig(tag, hinge_x, side):
        s = -1 if side == "L" else 1
        r = rig("rig_doors_" + tag + side, (hinge_x, s * CFG["shoulder_half"], 0.65),
                [("open", 0.0, 0.0, CFG["door_open"], "Door swing, degrees"),
                 ("detach", 0, 0, 1, "1 = door removed (wild wall for camera access)")],
                "%s %s door: hinges open; detaches as a wild wall" % ("Front" if tag == "F" else "Rear", "left" if side == "L" else "right"))
        p = pivot("pivot_door_" + tag + side, r)
        drive(p, "rotation_euler", "%sa*%.7f" % ("-" if s < 0 else "", DEG), {"a": (r, '["open"]')}, 2)
        return r, p
    door_pivots = {}
    for tag, hx in (("F", XFD), ("R", XB1)):
        for side in ("L", "R"):
            r, p = door_rig(tag, hx, side)
            door_pivots[tag + side] = (r, p)
            attach(parts["door_" + tag + side], p)
            attach(parts[("glass_front_" if tag == "F" else "glass_rear_") + side], p)
    for side in ("L", "R"):
        attach(bits["mirror_" + side], door_pivots["F" + side][1])

    hz = roof_z(XCOWL) + crown(XCOWL)
    r_hood = rig("rig_hood", (XCOWL, 0, hz), [("open", 0.0, 0.0, CFG["hood_open"], "Hood lift, degrees (hinged at the cowl)"),
                                               ("detach", 0, 0, 1, "1 = hood snapped off / removed")],
                 "Hood: hinges open at the cowl; detaches completely")
    p_hood = pivot("pivot_hood", r_hood)
    drive(p_hood, "rotation_euler", "a*%.7f" % DEG, {"a": (r_hood, '["open"]')}, 1)
    attach(parts["hood"], p_hood)

    tz = roof_z(XRE) + crown(XRE)
    r_tg = rig("rig_tailgate", (XRE, 0, tz), [("open", 0.0, 0.0, CFG["tailgate_open"], "Powered tailgate lift, degrees (top hinge)")],
               "Powered tailgate, top hinge")
    p_tg = pivot("pivot_tailgate", r_tg)
    drive(p_tg, "rotation_euler", "-a*%.7f" % DEG, {"a": (r_tg, '["open"]')}, 1)
    for n in ("tailgate", "glass_tailgate", "taillight_gate"):
        attach(parts[n], p_tg)

    ws = parts["glass_windshield"]
    r_ws = rig("rig_windshield", ((XCOWL + XWT) / 2, 0, (roof_z(XCOWL) + roof_z(XWT)) / 2 + 0.05),
               [("remove", 0, 0, 1, "1 = windshield out (one piece)")], "Windshield: removable as one piece (smashed out)")
    attach(ws, r_ws)
    gr = parts["glass_roof"]
    r_gr = rig("rig_glass_roof", ((RG0 + RG1) / 2, 0, ZR + CFG["roof_crown"] + 0.05), [("remove", 0, 0, 1, "1 = panoramic glass roof panel hidden")],
               "Panoramic glass roof panel: separate, hideable")
    attach(gr, r_gr)
    hide_when(gr, "rm", {"rm": (r_gr, '["remove"]')})

    # ---- wheels
    r_w = rig("rig_wheels", (0, 0, 0), [("spin", 0.0, -36000.0, 36000.0, "Wheel roll, degrees (+ = rolling forward)"),
                                         ("steer", 0.0, -CFG["steer_max"], CFG["steer_max"], "Front wheel steer, degrees (+ = left)")],
              "Wheel spin (all four) and front steer, for drive-by blocking", size=0.4)
    build_wheels(r_w)

    # ---- interior
    I = build_interior(parts)
    rs = CFG["rear_seat"]
    pz = rs["top_z"]; px = rs["cushion_x"][1]
    r_fold = rig("rig_rear_seats_fold", (px, 0, pz), [
        ("fold", 0.0, 0.0, 1.0, "Fold both rear seatbacks flat (one piece)"),
        ("fold_60", 0.0, 0.0, 1.0, "Fold the 60 section (driver side + centre seat)"),
        ("fold_40", 0.0, 0.0, 1.0, "Fold the 40 section (passenger side)")], "Rear seatbacks fold flat toward the cabin floor, as one piece or split 60/40")
    rear_pivots = {}
    split = -rs["half"] + 0.6 * 2 * rs["half"]
    for sec, y0, y1, heads in (("60", -rs["half"], split, (-rs["y"], 0.0)), ("40", split, rs["half"], (rs["y"],))):
        pv = pivot("pivot_seatback_" + sec, r_fold)
        drive(pv, "rotation_euler", "-max(a, b)*%.7f" % (CFG["seat_fold"] * DEG), {"a": (r_fold, '["fold"]'), "b": (r_fold, '["fold_%s"]' % sec)}, 1)
        bm = bmesh.new()
        seat_back_bm((px, pz), y0 + 0.005, y1 - 0.005, rs["back_h"], 0.10, rs["recline"], bm, 0, headrests=heads)
        box_uv(bm, 0.25)
        ob = mesh_obj("seatback_rear_" + sec, bm, "MOM_interior", ["leather"], 40)
        attach(ob, pv)
        rear_pivots[sec] = pv
    build_belts(rear_pivots)

    # glovebox
    gx0, gz0, gx1, gz1 = -0.74, 0.62, -0.68, 0.80
    r_gb = rig("rig_glovebox", (gx0, 0.42, gz0), [("open", 0.0, 0.0, CFG["glovebox_open"], "Glovebox lid, degrees (hinged at the bottom)")], "Glovebox lid on a bottom hinge")
    p_gb = pivot("pivot_glovebox", r_gb)
    drive(p_gb, "rotation_euler", "a*%.7f" % DEG, {"a": (r_gb, '["open"]')}, 1)
    ang = math.atan2(gx1 - gx0, gz1 - gz0)
    ln = math.hypot(gx1 - gx0, gz1 - gz0)
    c = Vector((gx0, 0.42, gz0)) + Matrix.Rotation(ang, 3, "Y") @ Vector((0.009, 0, ln / 2))
    lid = box_obj("glovebox_lid", "MOM_interior", (0.018, 0.40, ln), c, "dash", 0.004, Matrix.Rotation(ang, 3, "Y"))
    attach(lid, p_gb)

    # door LED strips + food tray
    for key, (r, p) in door_pivots.items():
        tag, side = key[0], key[1]
        s = -1 if side == "L" else 1
        xa, xb = (XFD + 0.06, XB0 - 0.06) if tag == "F" else (XB1 + 0.06, XRD - 0.08)
        strip = box_obj("led_strip_door_" + key, "MOM_interior", (xb - xa, 0.012, 0.012), ((xa + xb) / 2, s * 0.86, 0.86), "led_strip")
        attach(strip, p)
    r_fp, p_fp = door_pivots["FR"]
    r_tray = rig("rig_food_tray", ((XFD + XB0) / 2, 0.885, 0.925), [("extend", 0.0, 0.0, CFG["tray_reach"], "Tray slide-out, metres (horizontal, into the cabin)")],
                 "Food tray: slides out of the front passenger door under the window frame (blade-edged)", size=0.1)
    attach(r_tray, p_fp)
    bm = bmesh.new()
    pl_len = CFG["tray_reach"] - 0.04
    box_bm((0.30, pl_len, 0.012), (0, -pl_len / 2, 0), bm=bm)
    box_uv(bm, 0.2)
    plate = mesh_obj("food_tray_plate", bm, "MOM_interior", ["steel"])
    bm = bmesh.new()
    prof = [(0.0, 0.006), (-0.04, 0.0), (0.0, -0.006)]
    vs0 = [bm.verts.new((-0.15, y, z)) for y, z in prof]; vs1 = [bm.verts.new((0.15, y, z)) for y, z in prof]
    for i in range(3):
        j = (i + 1) % 3
        bm.faces.new((vs0[i], vs0[j], vs1[j], vs1[i]))
    bm.faces.new(vs0); bm.faces.new(list(reversed(vs1)))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    blade = mesh_obj("food_tray_blade", bm, "MOM_interior", ["steel"])
    for ob in (plate, blade):
        ob.parent = r_tray
    drive(plate, "scale", "max(0.001, (e - 0.04) / %.4f)" % pl_len, {"e": (r_tray, '["extend"]')}, 1)
    drive(blade, "location", "-max(e - 0.04, -0.04)", {"e": (r_tray, '["extend"]')}, 1)
    for ob in (plate, blade):
        hide_when(ob, "1 - min(1, e*200)", {"e": (r_tray, '["extend"]')})

    # trunk + cavity
    r_cov = rig("rig_tire_iron_cover", (0, 0, 0), [("remove", 0, 0, 1, "1 = trim cover off the tire-iron cavity")], "Tire-iron cavity cover (left rear wheel well)", size=0.08)
    build_trunk(r_cov)

    # ---- lights: headlights, interior, screens
    r_hl = rig("rig_headlights", (X0 - 0.1, 0, 0.8), [("intensity", 6.0, 0.0, 50.0, "Headlight emission strength (halogen white)")], "Headlight intensity")
    drive(principled(MAT["headlight"]).inputs["Emission Strength"], "default_value", "i", {"i": (r_hl, '["intensity"]')})
    for S, s in (("L", -1), ("R", 1)):
        sp = bpy.data.objects.new("light_head_" + S, bpy.data.lights.new("light_head_" + S, "SPOT"))
        sp.data.spot_size = 50 * DEG; sp.location = (X0 + 0.05, s * 0.55, 0.80); sp.rotation_euler = (0, 90 * DEG, 0)
        COLL["MOM_body"].objects.link(sp)
        drive(sp.data, "energy", "i*40", {"i": (r_hl, '["intensity"]')})
    r_il = rig("rig_interior_lights", (0, 0, 1.2), [
        ("strip_color", tuple(CFG["strip_color"]), 0.0, 1.0, "Ambient LED strip colour (doors + dash)", "COLOR"),
        ("strip_intensity", 2.5, 0.0, 30.0, "Ambient LED strip strength (key it to pulse to music / flicker)"),
        ("dome_color", tuple(CFG["dome_color"]), 0.0, 1.0, "Dome light colour", "COLOR"),
        ("dome_intensity", 1.5, 0.0, 30.0, "Dome light strength")], "Interior lighting: ambient LED strips and the dome light")
    sp = principled(MAT["led_strip"]); dp = principled(MAT["dome"])
    for i in range(3):
        drive(sp.inputs["Emission Color"], "default_value", "c", {"c": (r_il, '["strip_color"][%d]' % i)}, i)
        drive(dp.inputs["Emission Color"], "default_value", "c", {"c": (r_il, '["dome_color"][%d]' % i)}, i)
    drive(sp.inputs["Emission Strength"], "default_value", "v", {"v": (r_il, '["strip_intensity"]')})
    drive(dp.inputs["Emission Strength"], "default_value", "v", {"v": (r_il, '["dome_intensity"]')})
    for name, loc, prop, col, k in (("light_dome", (-0.10, 0, 1.45), "dome", "dome_color", 6), ("light_strip_fill", (0.2, 0, 0.75), "strip", "strip_color", 4)):
        lo = bpy.data.objects.new(name, bpy.data.lights.new(name, "POINT")); lo.location = loc; lo.data.shadow_soft_size = 0.2
        COLL["MOM_interior"].objects.link(lo)
        drive(lo.data, "energy", "v*%d" % k, {"v": (r_il, '["%s_intensity"]' % prop)})
        for i in range(3):
            drive(lo.data, "color", "c", {"c": (r_il, '["%s"][%d]' % (col, i))}, i)
    r_sc = rig("rig_screens", (-0.7, 0, 1.3), [("brightness", 2.0, 0.0, 20.0, "Emission strength of the console, dash and headrest displays")], "Display brightness (all four screens)")
    for k in ("screen_console", "screen_dash", "screen_headrest"):
        drive(principled(MAT[k]).inputs["Emission Strength"], "default_value", "v", {"v": (r_sc, '["brightness"]')})

    # ---- smart glass
    r_all = rig("prop_tint_all", (0, 0, CFG["height"] + 0.2), [("tint", 0.0, 0.0, 1.0, "Tint every window at once (each window takes the darker of this and its own)")],
                "Master tint for every window")
    for w in GLASS_WINDOWS:
        g = bpy.data.objects["glass_" + w]
        bpy.context.view_layer.update()
        ctr = sum((g.matrix_world @ v.co for v in g.data.vertices), Vector()) / max(1, len(g.data.vertices))
        r = rig("prop_tint_" + w, ctr, [("tint", 0.0, 0.0, 1.0, "Smart-glass tint: 0 = clear, 1 = fully black"),
                                        ("emission", 0.0, 0.0, 20.0, "Emission strength: the glass as a screen"),
                                        ("emission_color", (1.0, 1.0, 1.0), 0.0, 1.0, "Emission colour", "COLOR")],
                "Smart glass: %s window" % w.replace("_", " "), size=0.08)
        p = principled(MAT["glass_" + w])
        drive(p.inputs["Alpha"], "default_value", "0.30 + 0.70*max(t, a)", {"t": (r, '["tint"]'), "a": (r_all, '["tint"]')})
        for i, oc in enumerate(CFG["burn"]):
            drive(p.inputs["Emission Color"], "default_value", "e*(1 - u*(1-k)) + %.3f*u*(1-k)" % oc,
                  {"e": (r, '["emission_color"][%d]' % i), "u": V["u"], "k": V["k"]}, i)
        drive(p.inputs["Emission Strength"], "default_value", "max(e, 5*u*(1-k))", {"e": (r, '["emission"]'), "u": V["u"], "k": V["k"]})

    # ---- states
    hood = parts["hood"]
    crumpled = crumple_hood(hood)
    d_hood = offset_copy("decal_blood_hood", hood, 0.004, "state_bloodied", "blood", ((0, 1, 0), (-1, 0, 0)))
    d_ws = offset_copy("decal_blood_wscreen", ws, 0.004, "state_bloodied", "blood", ((0, 1, 0), (-0.6, 0, 0.8)))
    xc, zc, z0, z1, yh = gi
    bm = bmesh.new()
    vs = [bm.verts.new(v) for v in ((xc - 0.03, -yh, z0), (xc - 0.03, yh, z0), (xc - 0.03, yh, z1 + 0.05), (xc - 0.03, -yh, z1 + 0.05))]
    bm.faces.new(vs)
    planar_uv(bm, (0, 1, 0), (0, 0, 1))
    d_gr = mesh_obj("decal_blood_grille", bm, "state_bloodied", ["blood"])
    clean = "(1-k)"
    hide_when(hood, "max(d, max(c, o)*%s)" % clean, {"d": (r_hood, '["detach"]'), "c": V["c"], "o": V["o"], "k": V["k"]})
    hide_when(crumpled, "1 - c*%s*(1 - o*%s)*(1-d)" % (clean, clean), {"d": (r_hood, '["detach"]'), "c": V["c"], "o": V["o"], "k": V["k"]})
    hide_when(d_hood, "1 - b*%s*(1 - c*%s)*(1 - o*%s)*(1-d)" % (clean, clean, clean), {"d": (r_hood, '["detach"]'), "b": V["b"], "c": V["c"], "o": V["o"], "k": V["k"]})
    hide_when(ws, "max(rm, o*%s)" % clean, {"rm": (r_ws, '["remove"]'), "o": V["o"], "k": V["k"]})
    hide_when(d_ws, "1 - b*%s*(1 - o*%s)*(1-rm)" % (clean, clean), {"rm": (r_ws, '["remove"]'), "b": V["b"], "o": V["o"], "k": V["k"]})
    hide_when(d_gr, "1 - b*%s" % clean, {"b": V["b"], "k": V["k"]})
    hide_when(emblem, "max(b, max(c, max(o, u)))*%s" % clean, {"b": V["b"], "c": V["c"], "o": V["o"], "u": V["u"], "k": V["k"]})
    hide_when(emblem_s, "1 - max(b, max(c, max(o, u)))*%s" % clean, {"b": V["b"], "c": V["c"], "o": V["o"], "u": V["u"], "k": V["k"]})
    for key, (r, p) in door_pivots.items():
        for ob in descendants(p):
            if ob.type == "MESH" and not ob.name.startswith("food_tray"):
                hide_when(ob, "d", {"d": (r, '["detach"]')})
    for ob in descendants(r_hood):
        if ob.type == "MESH" and ob.name not in ("hood", "hood_crumpled", "decal_blood_hood"):
            hide_when(ob, "d", {"d": (r_hood, '["detach"]')})
    # burning
    bx0, bx1 = X0 + 0.25, XCOWL - 0.08
    glow = box_obj("burn_glow_engine", "state_burning", (bx1 - bx0, 1.0, 0.04), ((bx0 + bx1) / 2, 0, 0.78), "burn_glow")
    cab = box_obj("burn_glow_cabin", "state_burning", (1.6, 1.2, 0.03), (0.35, 0, CFG["floor_z"] + 0.02), "burn_glow")
    fire_e = empty("vfx_fire_engine", "state_burning", ((bx0 + bx1) / 2, 0, 0.95), 0.3, "SPHERE")
    fire_c = empty("vfx_fire_cabin", "state_burning", (0.4, 0, 1.0), 0.3, "SPHERE")
    for ob in (fire_e, fire_c):
        ob["use"] = "Attach fire / smoke VFX here"
    bl = bpy.data.objects.new("light_burn", bpy.data.lights.new("light_burn", "POINT"))
    bl.location = (0.0, 0, 1.0); bl.data.color = CFG["burn"]; COLL["state_burning"].objects.link(bl)
    drive(bl.data, "energy", "400*u*(1-k)", {"u": V["u"], "k": V["k"]})
    for ob in (glow, cab, fire_e, fire_c):
        hide_when(ob, "1 - u*%s" % clean, {"u": V["u"], "k": V["k"]})
    REG["helpers"] += [("vfx_fire_engine", "Burning state: VFX attach point over the engine bay"),
                       ("vfx_fire_cabin", "Burning state: VFX attach point in the cabin")]

    # ---- blocking helpers
    build_marks_and_mounts()
    eval_scene()
    car_objs = export_objects()
    pts = world_verts(car_objs)
    fp = outline_obj("MOM_footprint", [(p.x, p.y) for p in pts], "helper_footprint")
    for key, (r, p) in door_pivots.items():
        r["open"] = float(CFG["door_open"])
    eval_scene()
    door_pts = world_verts([o for key, (r, p) in door_pivots.items() for o in descendants(p) if o.type == "MESH"])
    for key, (r, p) in door_pivots.items():
        r["open"] = 0.0
    eval_scene()
    fpo = outline_obj("MOM_footprint_doors_open", [(p.x, p.y) for p in pts + door_pts], "helper_doors", z=0.004)
    bm = bmesh.new()
    for p in pts:
        bm.verts.new(p)
    bmesh.ops.convex_hull(bm, input=bm.verts[:])
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if not v.link_faces], context="VERTS")
    hull = mesh_obj("MOM_collision_hull", bm, "MOM_helpers", ["helper_hull"])
    dec = hull.modifiers.new("decimate", "DECIMATE"); dec.ratio = min(1.0, 160 / max(1, len(hull.data.polygons)))
    eval_scene()
    hme = bpy.data.meshes.new_from_object(hull.evaluated_get(bpy.context.evaluated_depsgraph_get()))
    hull.modifiers.clear()
    bm = bmesh.new()
    for v in hme.vertices:
        bm.verts.new(v.co)
    bpy.data.meshes.remove(hme)
    bmesh.ops.convex_hull(bm, input=bm.verts[:])
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if not v.link_faces], context="VERTS")
    ctr = sum((v.co for v in bm.verts), Vector()) / len(bm.verts)
    for v in bm.verts:                                # decimation can pull the hull inside the car: grow it back out
        v.co = ctr + (v.co - ctr) * 1.03
    bm.to_mesh(hull.data); bm.free()
    hull.display_type = "WIRE"; hull.hide_render = True
    REG["helpers"] += [("MOM_collision_hull", "Convex low-poly hull (doors shut) for placement and clearance checks"),
                       ("MOM_footprint", "Ground outline of the car (mirrors included)"),
                       ("MOM_footprint_doors_open", "Ground outline with all four doors at %d deg" % CFG["door_open"])]
    return {"state": st, "footprints": [fp, fpo], "hull": hull, "parts": parts}


def write_readme(out, rep):
    R = []
    R.append("# M.O.M. picture car (Q-Tech Series One)\n")
    R.append("Blocking asset for Mock & Roll, built by `tools/mom/build_mom.py` (Blender %s). Everything comes from the `CFG` dict at the top of the script: change a number and rebuild.\n" % bpy.app.version_string)
    R.append("```\nblender -b --factory-startup -P tools/mom/build_mom.py -- --out ./export/ [--ship assets/vehicles/mom] [--no-render]\n```\n")
    R.append("## Files\n")
    R.append("| File | What |\n|---|---|")
    R.append("| `mom.blend` | Source: rigs, state toggles, helpers |")
    for s in STATES:
        R.append("| `mom_%s.glb` | The car in the `%s` state |" % (s, s))
    R.append("| `mom_helpers.glb` | Collision hull, footprints, actor marks, camera mounts |")
    R.append("| `previews/*.png` | Four exterior three-quarters, interior from `mount_rear_centre`, top-down footprint |")
    R.append("| `textures/*.png` | Generated textures (also packed into the .blend and embedded in each .glb) |")
    R.append("| `report.json` | Triangle counts and bounding dimensions |\n")
    R.append("## Size\n")
    d = rep["dimensions_m"]
    R.append("| | Built | Brief |\n|---|---|---|")
    R.append("| Length | %.3f m | %.2f m |" % (d["length"], CFG["length"]))
    R.append("| Width, no mirrors | %.3f m | %.2f m |" % (d["width_no_mirrors"], CFG["width"]))
    R.append("| Width with mirrors | %.3f m | |" % d["width_with_mirrors"])
    R.append("| Height incl. rails | %.3f m | %.2f m |" % (d["height"], CFG["height"]))
    R.append("| Wheelbase | %.2f m | %.2f m |" % (CFG["wheelbase"], CFG["wheelbase"]))
    R.append("| Ground clearance | %.2f m | %.2f m |" % (CFG["clearance"], CFG["clearance"]))
    R.append("| Triangles (clean state, as exported) | %d | under %d |\n" % (rep["tris_clean"], CFG["tri_budget"]))
    R.append("## Conventions (matched to the repo)\n")
    R.append("- glTF 2.0 binary, metres, Y-up on export, real-world scale. **Nose to -X**, left-hand drive (driver on Blender -Y, which is +Z in the app), the same as the other cars in `assets/vehicles` (`tools/prep-vehicle.py`).")
    R.append("- **Origin on the floor at the centre of the footprint** (the repo's car convention), not under the rear axle as the brief's fallback said. The rear axle midpoint is at x = +%.2f m." % XA)
    R.append("- Every window material is named `MOM_glass_*`. The app turns any glass-named material into its own see-through, reflective pane, so tint values only show in Blender and other DCCs. The app keeps the glass emission, so the burning glow still reads.")
    R.append("- Rigs are custom properties on `rig_*` empties, driving `pivot_*` empties. Every moving part sits at identity under its pivot, so outside Blender you can rotate or hide the `pivot_*` / `rig_*` node directly. Drivers don't export to glTF; the props travel as node extras.\n")
    R.append("## Collections\n")
    R.append("`MOM_body`, `MOM_interior`, `MOM_glass`, `MOM_rigs`, `MOM_states` (sub-collections `state_bloodied`, `state_hood_crumpled`, `state_burning`), `MOM_helpers`.\n")
    R.append("## Rigs\n")
    R.append("Set the property on the `rig_*` empty (Object Properties > Custom Properties). All are keyable.\n")
    R.append("| Control | Property | Default | Range | What it does |\n|---|---|---|---|---|")
    for ob, p, dflt, rng, desc in REG["props"]:
        if ob == "MOM_state":
            continue
        R.append("| `%s` | `%s` | %s | %s | %s |" % (ob, p, dflt, rng, desc))
    R.append("")
    R.append("Moving nodes: `pivot_door_FL/FR/RL/RR`, `pivot_hood`, `pivot_tailgate`, `pivot_steering`, `pivot_glovebox`, `pivot_trunk_floor`, `pivot_seatback_60`, `pivot_seatback_40`, `wheel_FL/FR` (steer) and `wheel_*_spin`; the tray parts `food_tray_plate` (scales) and `food_tray_blade` (slides).\n")
    R.append("## States\n")
    R.append("One master toggle per state on the `MOM_state` empty. Damage layers stack (`hood_crumpled` + `bloodied` works). `clean` = 1 overrides them all, so set `clean` to 0 before switching anything on. Each state is also exported as its own .glb.\n")
    R.append("| Toggle | Shows / hides |\n|---|---|")
    R.append("| `clean` | Showroom: every damage layer off |")
    R.append("| `bloodied` | `decal_blood_wscreen`, `decal_blood_hood`, `decal_blood_grille` (blood texture with alpha); scratched emblem |")
    R.append("| `hood_crumpled` | Swaps `hood` for `hood_crumpled` (rides the hood rig); scratched emblem |")
    R.append("| `hood_off_windshield_out` | Hides the hood and the windshield; the engine bay and front battery are open to camera; scratched emblem |")
    R.append("| `burning` | `burn_glow_engine`, `burn_glow_cabin`, orange glow on every window, `light_burn`, VFX empties `vfx_fire_engine` and `vfx_fire_cabin`; scratched emblem |\n")
    R.append("## Actor marks (seated eye height, facing forward)\n")
    R.append("| Mark | Seat | Position (x, y, z) m |\n|---|---|---|")
    for n, d_, p in REG["marks"]:
        R.append("| `%s` | %s | %s |" % (n, d_, p))
    R.append("\n## Camera mounts\n")
    R.append("Empties that use the camera convention: they look down local -Z with local +Y up, so a camera parented at identity lines up.\n")
    R.append("| Mount | Position (x, y, z) m | Shot |\n|---|---|---|")
    for n, d_, p in REG["mounts"]:
        R.append("| `%s` | %s | %s |" % (n, p, d_))
    R.append("\n## Other helpers\n")
    R.append("| Name | What |\n|---|---|")
    for n, d_ in REG["helpers"]:
        R.append("| `%s` | %s |" % (n, d_))
    R.append("\n## Named parts worth knowing\n")
    R.append("- Screens (flat 0-1 UVs, emissive, ready for video): `screen_console` (route map), `screen_dash` (MILES TO CRITICAL), `screen_headrest_L`, `screen_headrest_R`.")
    R.append("- Glass: `glass_windshield`, `glass_front_L/R`, `glass_rear_L/R`, `glass_quarter_L/R`, `glass_tailgate`, `glass_roof` (hideable; visible from inside).")
    R.append("- Belts, each its own object: `belt_driver`, `belt_front_pass`, `belt_rear_L`, `belt_rear_C`, `belt_rear_R`.")
    R.append("- Under the skin: `engine_bay_tub`, `battery_front` + `battery_panel_front` (red, battery symbol), `drive_unit_front`; trunk `trunk_floor_upholstery` (lifts), `battery_shield_L/R`, `battery_rear` + `battery_panel_rear`; `tire_iron_cavity`, `tire_iron`, `cover_tire_iron` (left rear wheel well).")
    R.append("- Emblem: `emblem_MOM` (chrome) and `emblem_MOM_scratched` (same mesh, scratched material), switched by the damage states.")
    R.append("- Lights for Blender renders only (not exported): `light_head_L/R`, `light_dome`, `light_strip_fill`, `light_burn`.\n")
    R.append("## Choices made where the brief was open\n")
    for n in REG["notes"]:
        R.append("- " + n)
    R.append("")
    with open(os.path.join(out, "README.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(R))


def main():
    args = parse_args()
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    B = build(args)
    st = B["state"]
    REG["notes"] += [
        "Origin and nose direction follow the repo's car convention (see Conventions), not the brief's rear-axle fallback.",
        "Poly target is about %d tris, well under the %d cap: docs/brief.md calls 100k+ tri cars the wrong weight class for a blocking proxy, and the asset has to stay cheap at 100 copies. Wheels share one mesh; every material is shared." % (CFG["tri_target"], CFG["tri_budget"]),
        "Body: one lofted shell, split into panels along its station lines (doors, hood, tailgate, glass, lights). Panels get thickness from a Solidify modifier (applied on export) with interior trim on the inside, so open doors and wild walls show a lined inside.",
        "Door hinges are on the front edge of each door (conventional rear doors, not coach doors). Doors open %d deg." % CFG["door_open"],
        "Food tray: rides the front passenger door, at the inner door trim just under the window frame. It is a plate that grows plus a blade-edged leading strip that slides, so nothing pokes out of the door skin when it is stowed. While stowed (extend = 0) it is hidden, so it isn't in the .glb files.",
        "Rear seats fold forward onto the cushion (%d deg) into a flat load floor level with the trunk floor. The 60 section is on the driver side and carries the centre seat. Rear belts and headrests fold with their seatback." % CFG["seat_fold"],
        "The hood hinges at the cowl and opens front-up. `detach` removes it; the `hood_off_windshield_out` state also hides it.",
        "Tire-iron cavity: a recess in the left trunk side trim, over the left rear wheel well, with a removable cover.",
        "Headlights are emissive panels split from the front fascia (one bar each side). The grille is a chrome diagonal lattice with the M.O.M emblem on an oval badge.",
        "Glass tint: alpha = 0.30 + 0.70 x tint (fully black at 1). `emission` / `emission_color` make any window a screen. The burning state pushes orange into every window's emission.",
        "Seated eye heights are for a 50th-percentile adult; marks are named by seat, never by character.",
        "Collision hull is convex: conservative for clearance, but it doesn't follow the cut-ins between the wheels.",
    ]

    # ---- exports per state
    rep = {"states": {}, "per_object_tris_clean": {}}
    exported = []
    for s in STATES:
        set_state(st, s)
        objs = export_objects()
        path = os.path.join(out, "mom_%s.glb" % s)
        gltf_export(path, objs)
        n, per = tri_count(objs)
        rep["states"][s] = {"file": os.path.basename(path), "tris": n, "objects": len(objs), "bytes": os.path.getsize(path)}
        if s == "clean":
            rep["per_object_tris_clean"] = dict(sorted(per.items(), key=lambda kv: -kv[1]))
            lo, hi = bounds(objs)
            lo2, hi2 = bounds([o for o in objs if not o.name.startswith("mirror_")])
            rep["dimensions_m"] = {"length": round(hi.x - lo.x, 3), "width_with_mirrors": round(hi.y - lo.y, 3),
                                   "width_no_mirrors": round(hi2.y - lo2.y, 3), "height": round(hi.z - lo.z, 3),
                                   "min": [round(v, 3) for v in lo], "max": [round(v, 3) for v in hi]}
            rep["tris_clean"] = n
        exported.append(path)
        log("exported", s, n, "tris", len(objs), "objects")
    set_state(st, "clean")
    hobjs = export_objects(only_helpers=True)
    gltf_export(os.path.join(out, "mom_helpers.glb"), hobjs)
    rep["helpers_tris"] = tri_count(hobjs)[0]
    fs, rsd = CFG["front_seat"], CFG["rear_seat"]
    rep["app_catalog_hint"] = {"lengthFt": round(rep["dimensions_m"]["length"] * 3.28084, 2),
                               "widthFt": round(rep["dimensions_m"]["width_with_mirrors"] * 3.28084, 2),
                               "heightFt": round(rep["dimensions_m"]["height"] * 3.28084, 2),
                               "roofFt": round((ZR + CFG["roof_crown"]) * 3.28084, 2)}
    with open(os.path.join(out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=2)
    write_readme(out, rep)
    bpy.ops.wm.save_as_mainfile(filepath=os.path.join(out, "mom.blend"), compress=True)
    log("saved blend")
    if args.ship:
        ship = os.path.abspath(args.ship)
        os.makedirs(ship, exist_ok=True)
        for p in exported:
            shutil.copy2(p, ship)
        log("shipped to", ship)
    if not args.no_render:
        render_previews(out, B["footprints"])
    log("DONE", json.dumps({"tris_clean": rep["tris_clean"], "dimensions_m": rep["dimensions_m"]}))


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(prog="build_mom.py")
    ap.add_argument("--out", default="./export/")
    ap.add_argument("--ship", default=None, help="also copy the state .glb files here (e.g. assets/vehicles/mom)")
    ap.add_argument("--no-render", action="store_true")
    return ap.parse_args(argv)


if __name__ == "__main__":
    main()
