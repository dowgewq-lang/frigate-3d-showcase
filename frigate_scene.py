"""
Procedural 18th-Century Three-Masted Frigate & Ocean Scene for Blender 4.x
==========================================================================
Self-contained, modular bpy script (zero external textures, plugins, or assets).
Compatible with Blender 4.0 - 4.3+ (Cycles & EEVEE/EEVEE Next).

Coordinate convention (ship local / world):
  +Y : Forward (Bow / Stem)
  -Y : Aft (Stern / Transom)
  +X : Starboard
  -X : Port
  +Z : Up (Z = 0.0 is waterline)
  rot X : Pitch (килевая качка)
  rot Y : Roll  (бортовая качка)
"""

import math
import bpy
import bmesh
from mathutils import Vector, Matrix, Euler

# ==============================================================================
# 1. CONFIGURATION
# ==============================================================================
CONFIG = {
    "WEATHER_PRESET": "STORM",         # "STORM" или "SUNNY"
    "ANIMATE_WEATHER_SWITCH": True,    # Плавный переход STORM -> SUNNY -> STORM на таймлайне
    "TOTAL_FRAMES": 480,               # 20 секунд при 24 fps
    "FPS": 24,
    "RENDER_ENGINE": "CYCLES",         # "CYCLES" или "BLENDER_EEVEE_NEXT"
    "USE_CPU_DENOISE": True,
    "CYCLES_SAMPLES": 64,
    "RENDER_RES_X": 1280,
    "RENDER_RES_Y": 720,
    "SHIP_SCALE": 1.0,                 # Реальный масштаб: длина ~28 м, ширина ~7.6 м, грот-мачта ~27 м
    "OCEAN_SIZE": 320.0,               # Размер детальной зоны океана (м)
    "OCEAN_VIEWPORT_RES": 10,
    "OCEAN_RENDER_RES": 18,
    "WIND_STRENGTH": 1.0,
    "YARD_BRACE_DEG": 21.0,            # Поворот реев по ветру (градусы)
    "SAVE_BLEND_PATH": "",             # Опционально: путь для сохранения .blend (например "/tmp/frigate.blend")
}

# ==============================================================================
# 2. UTILITIES & BLENDER 4.x COMPATIBILITY HELPERS
# ==============================================================================
def log_step(stage: str, detail: str = "") -> None:
    msg = f"[FRIGATE_GEN] {stage}"
    if detail:
        msg += f" — {detail}"
    print(msg, flush=True)


def set_bsdf_input(bsdf, name: str, value) -> None:
    """Safely assign Principled BSDF socket across Blender 4.0-4.3+."""
    if bsdf and name in bsdf.inputs:
        bsdf.inputs[name].default_value = value


def set_smooth_shading(obj, smooth: bool = True) -> None:
    """Blender 4.0-4.3 safe smooth/flat shading without deprecated use_auto_smooth."""
    if not obj or obj.type != 'MESH' or not obj.data:
        return
    mesh = obj.data
    vals = [smooth] * len(mesh.polygons)
    if vals:
        mesh.polygons.foreach_set("use_smooth", vals)
    mesh.update()


def clear_scene() -> None:
    """Cleanly remove all objects, collections, orphan meshes/materials/textures."""
    if bpy.context.object and bpy.context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')

    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)

    for col in list(bpy.data.collections):
        bpy.data.collections.remove(col)

    for block_group in (
        bpy.data.meshes,
        bpy.data.curves,
        bpy.data.materials,
        bpy.data.lights,
        bpy.data.cameras,
        bpy.data.textures,
        bpy.data.actions,
        bpy.data.worlds,
    ):
        for item in list(block_group):
            if item.users == 0:
                block_group.remove(item)


def create_collections() -> dict:
    names = [
        "COL_Ship_Hull",
        "COL_Ship_Ordnance",
        "COL_Ship_Masts_Yards",
        "COL_Ship_Sails",
        "COL_Ship_Rigging",
        "COL_Ship_Flags",
        "COL_Ocean",
        "COL_Environment",
        "COL_Cameras",
    ]
    cols = {}
    root = bpy.context.scene.collection
    for n in names:
        c = bpy.data.collections.new(n)
        root.children.link(c)
        cols[n] = c
    return cols


def link_obj(obj, collection, parent=None) -> bpy.types.Object:
    for c in list(obj.users_collection):
        c.objects.unlink(obj)
    collection.objects.link(obj)
    if parent is not None:
        obj.parent = parent
    return obj


def create_mesh_object(name: str, bm: bmesh.types.BMesh, collection, parent=None,
                       materials=None, smooth: bool = True) -> bpy.types.Object:
    mesh = bpy.data.meshes.new(name)
    bm.normal_update()
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    link_obj(obj, collection, parent)
    if materials:
        if isinstance(materials, (list, tuple)):
            for m in materials:
                obj.data.materials.append(m)
        else:
            obj.data.materials.append(materials)
    set_smooth_shading(obj, smooth)
    return obj


def create_box_bm(bm: bmesh.types.BMesh, size_xyz, center=(0, 0, 0),
                  rot_euler=(0, 0, 0), mat_idx: int = 0) -> None:
    sx, sy, sz = size_xyz
    mat = (
        Matrix.Translation(Vector(center))
        @ Euler(rot_euler, 'XYZ').to_matrix().to_4x4()
        @ Matrix.Diagonal((sx, sy, sz, 1.0))
    )
    res = bmesh.ops.create_cube(bm, size=1.0, matrix=mat)
    verts = set(res["verts"])
    for f in bm.faces:
        if all(v in verts for v in f.verts):
            f.material_index = mat_idx


def create_tapered_cylinder_bm(bm: bmesh.types.BMesh, p0: Vector, p1: Vector,
                               r0: float, r1: float, segments: int = 12,
                               cap_ends: bool = True, mat_idx: int = 0) -> None:
    """Create a tapered cylinder from p0 to p1 inside an existing BMesh."""
    axis = p1 - p0
    length = axis.length
    if length < 1e-5:
        return
    z_dir = axis.normalized()
    up = Vector((0, 0, 1)) if abs(z_dir.z) < 0.95 else Vector((1, 0, 0))
    x_dir = up.cross(z_dir).normalized()
    y_dir = z_dir.cross(x_dir).normalized()

    ring0 = []
    ring1 = []
    for i in range(segments):
        a = 2.0 * math.pi * i / segments
        ca, sa = math.cos(a), math.sin(a)
        radial = x_dir * ca + y_dir * sa
        ring0.append(bm.verts.new(p0 + radial * r0))
        ring1.append(bm.verts.new(p1 + radial * r1))

    for i in range(segments):
        ni = (i + 1) % segments
        f = bm.faces.new((ring0[i], ring0[ni], ring1[ni], ring1[i]))
        f.material_index = mat_idx

    if cap_ends:
        f0 = bm.faces.new(list(reversed(ring0)))
        f0.material_index = mat_idx
        f1 = bm.faces.new(ring1)
        f1.material_index = mat_idx


def create_rope_curve_object(name: str, segments_list: list, bevel_depth: float,
                             collection, parent, material, resolution_u: int = 4,
                             bevel_res: int = 2) -> bpy.types.Object:
    """Create a single Curve object containing multiple 3D rope splines."""
    curve_data = bpy.data.curves.new(name=name, type='CURVE')
    curve_data.dimensions = '3D'
    curve_data.resolution_u = resolution_u
    curve_data.bevel_depth = bevel_depth
    curve_data.bevel_resolution = bevel_res
    curve_data.use_fill_caps = False

    for pts in segments_list:
        if len(pts) < 2:
            continue
        spline = curve_data.splines.new('POLY')
        spline.points.add(len(pts) - 1)
        for idx, pt in enumerate(pts):
            spline.points[idx].co = (pt[0], pt[1], pt[2], 1.0)

    obj = bpy.data.objects.new(name, curve_data)
    link_obj(obj, collection, parent)
    obj.data.materials.append(material)
    return obj


# ==============================================================================
# 3. PROCEDURAL PBR MATERIAL LIBRARY
# ==============================================================================
def _new_material(name: str):
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (700, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (350, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat, nt, bsdf, out


def build_materials() -> dict:
    log_step("Materials", "Building procedural PBR material library")
    mats = {}

    # ------------------------------------------------------------------
    # 1. Mat_Hull_DarkOak — Tarred dark oak with waterline wet coat & AO
    # ------------------------------------------------------------------
    mat, nt, bsdf, _ = _new_material("Mat_Hull_DarkOak")
    tex_coord = nt.nodes.new("ShaderNodeTexCoord")
    mapping = nt.nodes.new("ShaderNodeMapping")
    mapping.inputs["Scale"].default_value = (1.5, 0.35, 3.2)
    nt.links.new(tex_coord.outputs["Object"], mapping.inputs["Vector"])

    wave = nt.nodes.new("ShaderNodeTexWave")
    wave.wave_type = 'BANDS'
    wave.bands_direction = 'Z'
    wave.inputs["Scale"].default_value = 3.5
    wave.inputs["Distortion"].default_value = 6.5
    wave.inputs["Detail"].default_value = 6.0
    nt.links.new(mapping.outputs["Vector"], wave.inputs["Vector"])

    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 18.0
    noise.inputs["Detail"].default_value = 8.0
    noise.inputs["Roughness"].default_value = 0.65
    nt.links.new(mapping.outputs["Vector"], noise.inputs["Vector"])

    mix_grain = nt.nodes.new("ShaderNodeMix")
    mix_grain.data_type = 'FLOAT'
    mix_grain.inputs["Factor"].default_value = 0.45
    nt.links.new(wave.outputs["Fac"], mix_grain.inputs["A"])
    nt.links.new(noise.outputs["Fac"], mix_grain.inputs["B"])

    ramp_col = nt.nodes.new("ShaderNodeValToRGB")
    ramp_col.color_ramp.elements[0].position = 0.15
    ramp_col.color_ramp.elements[0].color = (0.018, 0.012, 0.009, 1.0)
    ramp_col.color_ramp.elements[1].position = 0.85
    ramp_col.color_ramp.elements[1].color = (0.062, 0.038, 0.024, 1.0)
    nt.links.new(mix_grain.outputs["Result"], ramp_col.inputs["Fac"])

    ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
    ao.inputs["Distance"].default_value = 0.8
    nt.links.new(ramp_col.outputs["Color"], ao.inputs["Color"])

    mix_ao = nt.nodes.new("ShaderNodeMix")
    mix_ao.data_type = 'RGBA'
    mix_ao.blend_type = 'MULTIPLY'
    mix_ao.inputs["Factor"].default_value = 0.65
    nt.links.new(ramp_col.outputs["Color"], mix_ao.inputs["A"])
    nt.links.new(ao.outputs["AO"], mix_ao.inputs["B"])
    nt.links.new(mix_ao.outputs["Result"], bsdf.inputs["Base Color"])

    # Waterline wet sheen (Coat Weight + lower Roughness near Z <= 1.6m)
    sep_xyz = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tex_coord.outputs["Object"], sep_xyz.inputs["Vector"])
    wet_map = nt.nodes.new("ShaderNodeMapRange")
    wet_map.clamp = True
    wet_map.inputs["From Min"].default_value = -0.5
    wet_map.inputs["From Max"].default_value = 2.2
    wet_map.inputs["To Min"].default_value = 0.92
    wet_map.inputs["To Max"].default_value = 0.12
    nt.links.new(sep_xyz.outputs["Z"], wet_map.inputs["Value"])
    if "Coat Weight" in bsdf.inputs:
        nt.links.new(wet_map.outputs["Result"], bsdf.inputs["Coat Weight"])
    set_bsdf_input(bsdf, "Coat Roughness", 0.14)
    set_bsdf_input(bsdf, "Specular IOR Level", 0.48)

    rough_map = nt.nodes.new("ShaderNodeMapRange")
    rough_map.clamp = True
    rough_map.inputs["From Min"].default_value = 0.0
    rough_map.inputs["From Max"].default_value = 1.0
    rough_map.inputs["To Min"].default_value = 0.72
    rough_map.inputs["To Max"].default_value = 0.24
    nt.links.new(wet_map.outputs["Result"], rough_map.inputs["Value"])
    nt.links.new(rough_map.outputs["Result"], bsdf.inputs["Roughness"])

    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.28
    bump.inputs["Distance"].default_value = 0.02
    nt.links.new(mix_grain.outputs["Result"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    mats["Mat_Hull_DarkOak"] = mat

    # ------------------------------------------------------------------
    # 1b. Mat_Hull_Copper — Weathered dark copper sheathing below waterline
    # ------------------------------------------------------------------
    mat, nt, bsdf, _ = _new_material("Mat_Hull_Copper")
    tc = nt.nodes.new("ShaderNodeTexCoord")
    n_cop = nt.nodes.new("ShaderNodeTexNoise")
    n_cop.inputs["Scale"].default_value = 6.5
    n_cop.inputs["Detail"].default_value = 8.0
    nt.links.new(tc.outputs["Object"], n_cop.inputs["Vector"])
    rc = nt.nodes.new("ShaderNodeValToRGB")
    rc.color_ramp.elements[0].position = 0.25
    rc.color_ramp.elements[0].color = (0.045, 0.032, 0.022, 1.0)
    rc.color_ramp.elements[1].position = 0.78
    rc.color_ramp.elements[1].color = (0.11, 0.055, 0.032, 1.0)
    nt.links.new(n_cop.outputs["Fac"], rc.inputs["Fac"])
    nt.links.new(rc.outputs["Color"], bsdf.inputs["Base Color"])
    set_bsdf_input(bsdf, "Metallic", 0.55)
    set_bsdf_input(bsdf, "Roughness", 0.32)
    set_bsdf_input(bsdf, "Coat Weight", 0.85)
    set_bsdf_input(bsdf, "Coat Roughness", 0.1)
    mats["Mat_Hull_Copper"] = mat

    # ------------------------------------------------------------------
    # 2. Mat_Hull_Ochre — Historical Nelson ochre / mustard gun-deck band
    # ------------------------------------------------------------------
    mat, nt, bsdf, _ = _new_material("Mat_Hull_Ochre")
    tc = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (1.2, 0.5, 4.0)
    nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])

    n1 = nt.nodes.new("ShaderNodeTexNoise")
    n1.inputs["Scale"].default_value = 12.0
    n1.inputs["Detail"].default_value = 7.0
    n1.inputs["Roughness"].default_value = 0.65
    nt.links.new(mp.outputs["Vector"], n1.inputs["Vector"])

    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.2
    ramp.color_ramp.elements[0].color = (0.34, 0.20, 0.045, 1.0)
    ramp.color_ramp.elements[1].position = 0.82
    ramp.color_ramp.elements[1].color = (0.62, 0.42, 0.11, 1.0)
    nt.links.new(n1.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])

    rmap = nt.nodes.new("ShaderNodeMapRange")
    rmap.inputs["To Min"].default_value = 0.45
    rmap.inputs["To Max"].default_value = 0.75
    nt.links.new(n1.outputs["Fac"], rmap.inputs["Value"])
    nt.links.new(rmap.outputs["Result"], bsdf.inputs["Roughness"])
    set_bsdf_input(bsdf, "Coat Weight", 0.18)
    set_bsdf_input(bsdf, "Coat Roughness", 0.22)

    bmp = nt.nodes.new("ShaderNodeBump")
    bmp.inputs["Strength"].default_value = 0.18
    bmp.inputs["Distance"].default_value = 0.015
    nt.links.new(n1.outputs["Fac"], bmp.inputs["Height"])
    nt.links.new(bmp.outputs["Normal"], bsdf.inputs["Normal"])
    mats["Mat_Hull_Ochre"] = mat

    # ------------------------------------------------------------------
    # 3. Mat_Deck_Teak — Sun-bleached planked teak deck with caulked seams
    # ------------------------------------------------------------------
    mat, nt, bsdf, _ = _new_material("Mat_Deck_Teak")
    tc = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (1.0, 1.0, 1.0)
    nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])

    brick = nt.nodes.new("ShaderNodeTexBrick")
    brick.offset = 0.5
    brick.inputs["Scale"].default_value = 1.0
    brick.inputs["Brick Width"].default_value = 0.24
    brick.inputs["Row Height"].default_value = 3.8
    brick.inputs["Mortar Size"].default_value = 0.014
    brick.inputs["Mortar Smooth"].default_value = 0.15
    brick.inputs["Color1"].default_value = (0.28, 0.20, 0.12, 1.0)
    brick.inputs["Color2"].default_value = (0.19, 0.13, 0.075, 1.0)
    brick.inputs["Mortar"].default_value = (0.025, 0.02, 0.015, 1.0)
    nt.links.new(mp.outputs["Vector"], brick.inputs["Vector"])

    n_wet = nt.nodes.new("ShaderNodeTexNoise")
    n_wet.inputs["Scale"].default_value = 0.35
    n_wet.inputs["Detail"].default_value = 5.0
    nt.links.new(tc.outputs["Object"], n_wet.inputs["Vector"])

    nt.links.new(brick.outputs["Color"], bsdf.inputs["Base Color"])
    rmap = nt.nodes.new("ShaderNodeMapRange")
    rmap.inputs["To Min"].default_value = 0.32
    rmap.inputs["To Max"].default_value = 0.72
    nt.links.new(n_wet.outputs["Fac"], rmap.inputs["Value"])
    nt.links.new(rmap.outputs["Result"], bsdf.inputs["Roughness"])
    set_bsdf_input(bsdf, "Coat Weight", 0.25)
    set_bsdf_input(bsdf, "Coat Roughness", 0.18)

    bmp = nt.nodes.new("ShaderNodeBump")
    bmp.inputs["Strength"].default_value = 0.32
    bmp.inputs["Distance"].default_value = 0.012
    nt.links.new(brick.outputs["Fac"], bmp.inputs["Height"])
    nt.links.new(bmp.outputs["Normal"], bsdf.inputs["Normal"])
    mats["Mat_Deck_Teak"] = mat

    # ------------------------------------------------------------------
    # 4. Mat_Sail_Canvas — Heavy unbleached canvas with seams + translucency
    # ------------------------------------------------------------------
    mat, nt, bsdf, out = _new_material("Mat_Sail_Canvas")
    tc = nt.nodes.new("ShaderNodeTexCoord")

    # Vertical cloth panel seams along UV.x
    sep_uv = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["UV"], sep_uv.inputs["Vector"])

    seam_wave = nt.nodes.new("ShaderNodeTexWave")
    seam_wave.wave_type = 'BANDS'
    seam_wave.bands_direction = 'X'
    seam_wave.wave_profile = 'SAW'
    seam_wave.inputs["Scale"].default_value = 6.5
    seam_wave.inputs["Distortion"].default_value = 0.2
    nt.links.new(tc.outputs["UV"], seam_wave.inputs["Vector"])

    seam_ramp = nt.nodes.new("ShaderNodeValToRGB")
    seam_ramp.color_ramp.elements[0].position = 0.0
    seam_ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    seam_ramp.color_ramp.elements[1].position = 0.07
    seam_ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
    nt.links.new(seam_wave.outputs["Fac"], seam_ramp.inputs["Fac"])

    # Fine weave noise + weathered patches
    n_patch = nt.nodes.new("ShaderNodeTexNoise")
    n_patch.inputs["Scale"].default_value = 3.2
    n_patch.inputs["Detail"].default_value = 6.0
    nt.links.new(tc.outputs["UV"], n_patch.inputs["Vector"])

    n_weave = nt.nodes.new("ShaderNodeTexNoise")
    n_weave.inputs["Scale"].default_value = 140.0
    n_weave.inputs["Detail"].default_value = 4.0
    nt.links.new(tc.outputs["UV"], n_weave.inputs["Vector"])

    col_ramp = nt.nodes.new("ShaderNodeValToRGB")
    col_ramp.color_ramp.elements[0].position = 0.2
    col_ramp.color_ramp.elements[0].color = (0.58, 0.52, 0.42, 1.0)
    col_ramp.color_ramp.elements[1].position = 0.85
    col_ramp.color_ramp.elements[1].color = (0.82, 0.77, 0.67, 1.0)
    nt.links.new(n_patch.outputs["Fac"], col_ramp.inputs["Fac"])

    mix_seam = nt.nodes.new("ShaderNodeMix")
    mix_seam.data_type = 'RGBA'
    mix_seam.blend_type = 'MULTIPLY'
    mix_seam.inputs["Factor"].default_value = 0.28
    nt.links.new(col_ramp.outputs["Color"], mix_seam.inputs["A"])
    nt.links.new(seam_ramp.outputs["Color"], mix_seam.inputs["B"])

    nt.links.new(mix_seam.outputs["Result"], bsdf.inputs["Base Color"])
    set_bsdf_input(bsdf, "Roughness", 0.86)
    set_bsdf_input(bsdf, "Sheen Weight", 0.25)
    set_bsdf_input(bsdf, "Sheen Roughness", 0.65)
    set_bsdf_input(bsdf, "Subsurface Weight", 0.18)
    set_bsdf_input(bsdf, "Subsurface Scale", 0.04)

    mix_h = nt.nodes.new("ShaderNodeMix")
    mix_h.data_type = 'FLOAT'
    mix_h.inputs["Factor"].default_value = 0.35
    nt.links.new(seam_ramp.outputs["Color"], mix_h.inputs["A"])
    nt.links.new(n_weave.outputs["Fac"], mix_h.inputs["B"])

    bmp = nt.nodes.new("ShaderNodeBump")
    bmp.inputs["Strength"].default_value = 0.22
    bmp.inputs["Distance"].default_value = 0.008
    nt.links.new(mix_h.outputs["Result"], bmp.inputs["Height"])
    nt.links.new(bmp.outputs["Normal"], bsdf.inputs["Normal"])

    # Translucent BSDF mix (0.30) for warm sunlit & cloud-backlit glow through sails
    translucent = nt.nodes.new("ShaderNodeBsdfTranslucent")
    translucent.location = (350, -320)
    nt.links.new(mix_seam.outputs["Result"], translucent.inputs["Color"])
    nt.links.new(bmp.outputs["Normal"], translucent.inputs["Normal"])

    mix_shader = nt.nodes.new("ShaderNodeMixShader")
    mix_shader.location = (560, 0)
    mix_shader.inputs["Fac"].default_value = 0.30
    nt.links.new(bsdf.outputs["BSDF"], mix_shader.inputs[1])
    nt.links.new(translucent.outputs["BSDF"], mix_shader.inputs[2])
    nt.links.new(mix_shader.outputs["Shader"], out.inputs["Surface"])
    mats["Mat_Sail_Canvas"] = mat

    # ------------------------------------------------------------------
    # 5. Mat_Rope_Hemp — Matte weathered hemp rigging
    # ------------------------------------------------------------------
    mat, nt, bsdf, _ = _new_material("Mat_Rope_Hemp")
    tc = nt.nodes.new("ShaderNodeTexCoord")
    n_r = nt.nodes.new("ShaderNodeTexNoise")
    n_r.inputs["Scale"].default_value = 35.0
    n_r.inputs["Detail"].default_value = 6.0
    nt.links.new(tc.outputs["Object"], n_r.inputs["Vector"])
    rr = nt.nodes.new("ShaderNodeValToRGB")
    rr.color_ramp.elements[0].color = (0.09, 0.065, 0.04, 1.0)
    rr.color_ramp.elements[1].color = (0.20, 0.15, 0.095, 1.0)
    nt.links.new(n_r.outputs["Fac"], rr.inputs["Fac"])
    nt.links.new(rr.outputs["Color"], bsdf.inputs["Base Color"])
    set_bsdf_input(bsdf, "Roughness", 0.90)
    mats["Mat_Rope_Hemp"] = mat

    # ------------------------------------------------------------------
    # 6. Mat_Cannon_Iron — Dark cast iron with metallic patina
    # ------------------------------------------------------------------
    mat, nt, bsdf, _ = _new_material("Mat_Cannon_Iron")
    tc = nt.nodes.new("ShaderNodeTexCoord")
    n_i = nt.nodes.new("ShaderNodeTexNoise")
    n_i.inputs["Scale"].default_value = 18.0
    n_i.inputs["Detail"].default_value = 8.0
    nt.links.new(tc.outputs["Object"], n_i.inputs["Vector"])
    ri = nt.nodes.new("ShaderNodeValToRGB")
    ri.color_ramp.elements[0].color = (0.035, 0.038, 0.042, 1.0)
    ri.color_ramp.elements[1].color = (0.11, 0.115, 0.12, 1.0)
    nt.links.new(n_i.outputs["Fac"], ri.inputs["Fac"])
    nt.links.new(ri.outputs["Color"], bsdf.inputs["Base Color"])
    set_bsdf_input(bsdf, "Metallic", 0.90)
    rm = nt.nodes.new("ShaderNodeMapRange")
    rm.inputs["To Min"].default_value = 0.35
    rm.inputs["To Max"].default_value = 0.52
    nt.links.new(n_i.outputs["Fac"], rm.inputs["Value"])
    nt.links.new(rm.outputs["Result"], bsdf.inputs["Roughness"])
    bmp = nt.nodes.new("ShaderNodeBump")
    bmp.inputs["Strength"].default_value = 0.16
    bmp.inputs["Distance"].default_value = 0.006
    nt.links.new(n_i.outputs["Fac"], bmp.inputs["Height"])
    nt.links.new(bmp.outputs["Normal"], bsdf.inputs["Normal"])
    mats["Mat_Cannon_Iron"] = mat

    # ------------------------------------------------------------------
    # 7. Mat_Brass — Aged gilded brass for stern carvings & figurehead
    # ------------------------------------------------------------------
    mat, nt, bsdf, _ = _new_material("Mat_Brass")
    tc = nt.nodes.new("ShaderNodeTexCoord")
    n_b = nt.nodes.new("ShaderNodeTexNoise")
    n_b.inputs["Scale"].default_value = 14.0
    n_b.inputs["Detail"].default_value = 6.0
    nt.links.new(tc.outputs["Object"], n_b.inputs["Vector"])
    rb = nt.nodes.new("ShaderNodeValToRGB")
    rb.color_ramp.elements[0].color = (0.45, 0.30, 0.08, 1.0)
    rb.color_ramp.elements[1].color = (0.85, 0.64, 0.20, 1.0)
    nt.links.new(n_b.outputs["Fac"], rb.inputs["Fac"])
    nt.links.new(rb.outputs["Color"], bsdf.inputs["Base Color"])
    set_bsdf_input(bsdf, "Metallic", 0.92)
    set_bsdf_input(bsdf, "Roughness", 0.30)
    mats["Mat_Brass"] = mat

    # ------------------------------------------------------------------
    # 8. Mat_Stern_Glass — Reflective cabin glass with subtle warm glow
    # ------------------------------------------------------------------
    mat, nt, bsdf, _ = _new_material("Mat_Stern_Glass")
    set_bsdf_input(bsdf, "Base Color", (0.04, 0.05, 0.06, 1.0))
    set_bsdf_input(bsdf, "Roughness", 0.06)
    set_bsdf_input(bsdf, "IOR", 1.52)
    set_bsdf_input(bsdf, "Coat Weight", 1.0)
    set_bsdf_input(bsdf, "Coat Roughness", 0.02)
    set_bsdf_input(bsdf, "Emission Color", (1.0, 0.56, 0.16, 1.0))
    set_bsdf_input(bsdf, "Emission Strength", 0.72)
    mats["Mat_Stern_Glass"] = mat

    # ------------------------------------------------------------------
    # 9. Mat_Ensign_Flag — Pure procedural 18th-c Red Ensign (no images!)
    #    UV.x = 0 at hoist (flagstaff), 1 at fly; UV.y = 0 bottom, 1 top.
    #    Canton occupies x in [0, 0.48], y in [0.50, 1.00].
    # ------------------------------------------------------------------
    mat, nt, bsdf, out = _new_material("Mat_Ensign_Flag")
    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["UV"], sep.inputs["Vector"])

    def math_node(op, a=None, b=None):
        n = nt.nodes.new("ShaderNodeMath")
        n.operation = op
        if a is not None:
            if isinstance(a, (int, float)):
                n.inputs[0].default_value = a
            else:
                nt.links.new(a, n.inputs[0])
        if b is not None:
            if isinstance(b, (int, float)):
                n.inputs[1].default_value = b
            else:
                nt.links.new(b, n.inputs[1])
        return n.outputs["Value"]

    # Canton mask: (u < 0.48) * (v > 0.50)
    in_u = math_node('LESS_THAN', sep.outputs["X"], 0.48)
    in_v = math_node('GREATER_THAN', sep.outputs["Y"], 0.50)
    canton_mask = math_node('MULTIPLY', in_u, in_v)

    # Local canton coords cu, cv in [0, 1]
    cu = math_node('DIVIDE', sep.outputs["X"], 0.48)
    cv = math_node('MULTIPLY', math_node('SUBTRACT', sep.outputs["Y"], 0.50), 2.0)

    # Diagonals (St Andrew saltire): |cu - cv| and |cu + cv - 1|
    d1 = math_node('ABSOLUTE', math_node('SUBTRACT', cu, cv))
    d2 = math_node('ABSOLUTE', math_node('SUBTRACT', math_node('ADD', cu, cv), 1.0))
    dmin = math_node('MINIMUM', d1, d2)
    white_diag = math_node('LESS_THAN', dmin, 0.13)
    red_diag = math_node('LESS_THAN', dmin, 0.055)

    # Orthogonal cross (St George): |cu - 0.5| and |cv - 0.5|
    cx = math_node('ABSOLUTE', math_node('SUBTRACT', cu, 0.5))
    cy = math_node('ABSOLUTE', math_node('SUBTRACT', cv, 0.5))
    cmin = math_node('MINIMUM', cx, cy)
    white_cross = math_node('LESS_THAN', cmin, 0.16)
    red_cross = math_node('LESS_THAN', cmin, 0.095)

    def mix_rgba(fac, col_a, col_b):
        m = nt.nodes.new("ShaderNodeMix")
        m.data_type = 'RGBA'
        nt.links.new(fac, m.inputs["Factor"])
        if isinstance(col_a, tuple):
            m.inputs["A"].default_value = col_a
        else:
            nt.links.new(col_a, m.inputs["A"])
        if isinstance(col_b, tuple):
            m.inputs["B"].default_value = col_b
        else:
            nt.links.new(col_b, m.inputs["B"])
        return m.outputs["Result"]

    col_red = (0.48, 0.025, 0.025, 1.0)
    col_blue = (0.015, 0.045, 0.22, 1.0)
    col_white = (0.86, 0.84, 0.78, 1.0)

    canton_col = mix_rgba(white_diag, col_blue, col_white)
    canton_col = mix_rgba(red_diag, canton_col, col_red)
    canton_col = mix_rgba(white_cross, canton_col, col_white)
    canton_col = mix_rgba(red_cross, canton_col, col_red)
    flag_col = mix_rgba(canton_mask, col_red, canton_col)

    # Subtle fabric grain & weathering
    n_f = nt.nodes.new("ShaderNodeTexNoise")
    n_f.inputs["Scale"].default_value = 95.0
    n_f.inputs["Detail"].default_value = 5.0
    nt.links.new(tc.outputs["UV"], n_f.inputs["Vector"])

    nt.links.new(flag_col, bsdf.inputs["Base Color"])
    set_bsdf_input(bsdf, "Roughness", 0.82)
    set_bsdf_input(bsdf, "Sheen Weight", 0.35)

    bmp = nt.nodes.new("ShaderNodeBump")
    bmp.inputs["Strength"].default_value = 0.18
    bmp.inputs["Distance"].default_value = 0.005
    nt.links.new(n_f.outputs["Fac"], bmp.inputs["Height"])
    nt.links.new(bmp.outputs["Normal"], bsdf.inputs["Normal"])

    tr = nt.nodes.new("ShaderNodeBsdfTranslucent")
    nt.links.new(flag_col, tr.inputs["Color"])
    nt.links.new(bmp.outputs["Normal"], tr.inputs["Normal"])
    ms = nt.nodes.new("ShaderNodeMixShader")
    ms.inputs["Fac"].default_value = 0.25
    nt.links.new(bsdf.outputs["BSDF"], ms.inputs[1])
    nt.links.new(tr.outputs["BSDF"], ms.inputs[2])
    nt.links.new(ms.outputs["Shader"], out.inputs["Surface"])
    mats["Mat_Ensign_Flag"] = mat

    # ------------------------------------------------------------------
    # 9b. Mat_Pennant_Red — Long crimson masthead pennant
    # ------------------------------------------------------------------
    mat, nt, bsdf, out = _new_material("Mat_Pennant_Red")
    set_bsdf_input(bsdf, "Base Color", (0.50, 0.025, 0.025, 1.0))
    set_bsdf_input(bsdf, "Roughness", 0.80)
    tr = nt.nodes.new("ShaderNodeBsdfTranslucent")
    tr.inputs["Color"].default_value = (0.55, 0.04, 0.03, 1.0)
    ms = nt.nodes.new("ShaderNodeMixShader")
    ms.inputs["Fac"].default_value = 0.28
    nt.links.new(bsdf.outputs["BSDF"], ms.inputs[1])
    nt.links.new(tr.outputs["BSDF"], ms.inputs[2])
    nt.links.new(ms.outputs["Shader"], out.inputs["Surface"])
    mats["Mat_Pennant_Red"] = mat

    # ------------------------------------------------------------------
    # 10. Mat_Ocean — Dynamic STORM <-> SUNNY water + Ocean foam mask
    # ------------------------------------------------------------------
    mat, nt, bsdf, _ = _new_material("Mat_Ocean")

    w_val = nt.nodes.new("ShaderNodeValue")
    w_val.name = "Weather_Factor"
    w_val.label = "Weather_Factor (0=STORM, 1=SUNNY)"
    w_val.outputs["Value"].default_value = 0.0 if CONFIG["WEATHER_PRESET"] == "STORM" else 1.0

    # Deep water base color: STORM dark slate-teal vs SUNNY rich azure
    mix_water = nt.nodes.new("ShaderNodeMix")
    mix_water.data_type = 'RGBA'
    mix_water.inputs["A"].default_value = (0.008, 0.022, 0.028, 1.0)  # STORM
    mix_water.inputs["B"].default_value = (0.005, 0.055, 0.145, 1.0)  # SUNNY
    nt.links.new(w_val.outputs["Value"], mix_water.inputs["Factor"])

    # Ocean foam attribute + fine procedural noise
    attr_foam = nt.nodes.new("ShaderNodeAttribute")
    attr_foam.attribute_name = "foam"

    tc = nt.nodes.new("ShaderNodeTexCoord")
    mp_rip = nt.nodes.new("ShaderNodeMapping")
    mp_rip.name = "Ocean_Ripple_Mapping"
    nt.links.new(tc.outputs["Object"], mp_rip.inputs["Vector"])

    n_foam = nt.nodes.new("ShaderNodeTexNoise")
    n_foam.inputs["Scale"].default_value = 0.85
    n_foam.inputs["Detail"].default_value = 9.0
    n_foam.inputs["Roughness"].default_value = 0.72
    nt.links.new(mp_rip.outputs["Vector"], n_foam.inputs["Vector"])

    foam_mul = nt.nodes.new("ShaderNodeMath")
    foam_mul.operation = 'MULTIPLY'
    nt.links.new(attr_foam.outputs["Fac"], foam_mul.inputs[0])
    nt.links.new(n_foam.outputs["Fac"], foam_mul.inputs[1])

    foam_ramp = nt.nodes.new("ShaderNodeValToRGB")
    foam_ramp.color_ramp.elements[0].position = 0.14
    foam_ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    foam_ramp.color_ramp.elements[1].position = 0.44
    foam_ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
    nt.links.new(foam_mul.outputs["Value"], foam_ramp.inputs["Fac"])

    # Foam tint slightly grayer in storm, brighter white in sun
    mix_foam_col = nt.nodes.new("ShaderNodeMix")
    mix_foam_col.data_type = 'RGBA'
    mix_foam_col.inputs["A"].default_value = (0.58, 0.63, 0.66, 1.0)
    mix_foam_col.inputs["B"].default_value = (0.86, 0.90, 0.93, 1.0)
    nt.links.new(w_val.outputs["Value"], mix_foam_col.inputs["Factor"])

    final_col = nt.nodes.new("ShaderNodeMix")
    final_col.data_type = 'RGBA'
    nt.links.new(foam_ramp.outputs["Color"], final_col.inputs["Factor"])
    nt.links.new(mix_water.outputs["Result"], final_col.inputs["A"])
    nt.links.new(mix_foam_col.outputs["Result"], final_col.inputs["B"])
    nt.links.new(final_col.outputs["Result"], bsdf.inputs["Base Color"])

    # Roughness: glossy sea (0.05-0.08) -> rough foam (0.78)
    mix_rough = nt.nodes.new("ShaderNodeMix")
    mix_rough.data_type = 'FLOAT'
    mix_rough.inputs["A"].default_value = 0.055
    mix_rough.inputs["B"].default_value = 0.78
    nt.links.new(foam_ramp.outputs["Color"], mix_rough.inputs["Factor"])
    nt.links.new(mix_rough.outputs["Result"], bsdf.inputs["Roughness"])

    set_bsdf_input(bsdf, "IOR", 1.333)
    set_bsdf_input(bsdf, "Specular IOR Level", 0.62)
    set_bsdf_input(bsdf, "Coat Weight", 0.35)
    set_bsdf_input(bsdf, "Coat Roughness", 0.03)

    # Dual-scale micro-ripple bump on top of Ocean geometry
    n_rip1 = nt.nodes.new("ShaderNodeTexNoise")
    n_rip1.inputs["Scale"].default_value = 0.55
    n_rip1.inputs["Detail"].default_value = 8.0
    n_rip1.inputs["Roughness"].default_value = 0.58
    nt.links.new(mp_rip.outputs["Vector"], n_rip1.inputs["Vector"])

    n_rip2 = nt.nodes.new("ShaderNodeTexNoise")
    n_rip2.inputs["Scale"].default_value = 2.8
    n_rip2.inputs["Detail"].default_value = 6.0
    n_rip2.inputs["Roughness"].default_value = 0.62
    nt.links.new(mp_rip.outputs["Vector"], n_rip2.inputs["Vector"])

    mix_rip = nt.nodes.new("ShaderNodeMix")
    mix_rip.data_type = 'FLOAT'
    mix_rip.inputs["Factor"].default_value = 0.35
    nt.links.new(n_rip1.outputs["Fac"], mix_rip.inputs["A"])
    nt.links.new(n_rip2.outputs["Fac"], mix_rip.inputs["B"])

    bmp = nt.nodes.new("ShaderNodeBump")
    bmp.inputs["Strength"].default_value = 0.22
    bmp.inputs["Distance"].default_value = 0.08
    nt.links.new(mix_rip.outputs["Result"], bmp.inputs["Height"])
    nt.links.new(bmp.outputs["Normal"], bsdf.inputs["Normal"])

    mats["Mat_Ocean"] = mat

    # ------------------------------------------------------------------
    # 11. Mat_Wake_Foam — Animated V-wake & bow wave alpha foam shader
    # ------------------------------------------------------------------
    mat, nt, bsdf, _ = _new_material("Mat_Wake_Foam")
    if hasattr(mat, "blend_method"):
        mat.blend_method = 'BLEND'

    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["UV"], sep.inputs["Vector"])

    # Animated scrolling mapping for trailing turbulence
    mp_w = nt.nodes.new("ShaderNodeMapping")
    mp_w.name = "Wake_Scroll_Mapping"
    mp_w.inputs["Scale"].default_value = (4.0, 12.0, 1.0)
    nt.links.new(tc.outputs["UV"], mp_w.inputs["Vector"])

    n_w1 = nt.nodes.new("ShaderNodeTexNoise")
    n_w1.inputs["Scale"].default_value = 2.6
    n_w1.inputs["Detail"].default_value = 9.0
    n_w1.inputs["Roughness"].default_value = 0.68
    nt.links.new(mp_w.outputs["Vector"], n_w1.inputs["Vector"])

    # UV.x: 0..1 across wake width (0.5 is centerline), UV.y: 0=stern end -> 1=bow
    # V-arms peak along |u - 0.5| ~ 0.14 + (1 - v) * 0.28, plus centerline stern wash
    def m_op(op, a, b=None):
        n = nt.nodes.new("ShaderNodeMath")
        n.operation = op
        if isinstance(a, (int, float)):
            n.inputs[0].default_value = a
        else:
            nt.links.new(a, n.inputs[0])
        if b is not None:
            if isinstance(b, (int, float)):
                n.inputs[1].default_value = b
            else:
                nt.links.new(b, n.inputs[1])
        return n.outputs["Value"]

    u_abs = m_op('ABSOLUTE', m_op('SUBTRACT', sep.outputs["X"], 0.5))
    one_minus_v = m_op('SUBTRACT', 1.0, sep.outputs["Y"])
    # Ideal Kelvin arm radial position
    arm_pos = m_op('ADD', 0.075, m_op('MULTIPLY', one_minus_v, 0.30))
    arm_dist = m_op('ABSOLUTE', m_op('SUBTRACT', u_abs, arm_pos))
    arm_mask = m_op('SUBTRACT', 1.0, m_op('MINIMUM', 1.0, m_op('DIVIDE', arm_dist, 0.10)))

    # Bow foam & hull side wash near v > 0.52 and narrow u_abs
    bow_mask = m_op('MULTIPLY',
                    m_op('GREATER_THAN', sep.outputs["Y"], 0.48),
                    m_op('SUBTRACT', 1.0, m_op('MINIMUM', 1.0, m_op('DIVIDE', u_abs, 0.16))))

    # Center turbulent wash trailing behind stern (v < 0.6)
    center_wash = m_op('MULTIPLY',
                       m_op('SUBTRACT', 1.0, m_op('MINIMUM', 1.0, m_op('DIVIDE', u_abs, 0.14))),
                       0.55)

    combined = m_op('MAXIMUM', m_op('MAXIMUM', arm_mask, bow_mask), center_wash)

    # Fade smoothly at aft edge (v->0) and bow tip (v->1)
    aft_fade = m_op('MINIMUM', 1.0, m_op('MULTIPLY', sep.outputs["Y"], 2.8))
    bow_fade = m_op('MINIMUM', 1.0, m_op('MULTIPLY', one_minus_v, 14.0))
    shaped = m_op('MULTIPLY', combined, m_op('MULTIPLY', aft_fade, bow_fade))

    noisy_foam = m_op('MULTIPLY', shaped, n_w1.outputs["Fac"])
    alpha_ramp = nt.nodes.new("ShaderNodeValToRGB")
    alpha_ramp.color_ramp.elements[0].position = 0.14
    alpha_ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    alpha_ramp.color_ramp.elements[1].position = 0.58
    alpha_ramp.color_ramp.elements[1].color = (0.85, 0.85, 0.85, 1.0)
    nt.links.new(noisy_foam, alpha_ramp.inputs["Fac"])

    set_bsdf_input(bsdf, "Base Color", (0.76, 0.81, 0.84, 1.0))
    set_bsdf_input(bsdf, "Roughness", 0.78)
    nt.links.new(alpha_ramp.outputs["Color"], bsdf.inputs["Alpha"])

    mats["Mat_Wake_Foam"] = mat
    return mats


# ==============================================================================
# 4. SHIP HULL, DECKS, STERN GALLERY & BOWSPRIT HEADRAILS
# ==============================================================================
def hull_sheer_z(y: float) -> float:
    """Longitudinal sheer (седлование) curve in meters: lowest at midships, higher at bow/stern."""
    yn = y / 14.0  # -1 at stern, +1 at bow
    if yn >= 0.0:
        return 0.65 * (yn ** 2.1)
    return 1.35 * ((-yn) ** 2.0)


def hull_half_beam(y: float, z_rel: float) -> float:
    """
    Compute realistic 18th-century frigate half-beam at longitudinal station y in [-13.6, +14.2]
    and vertical coordinate z_rel (height relative to waterline minus sheer).
    Includes full midbody, fine entry at bow, pinched run aft, and classic tumblehome above Z=0.4.
    """
    # Longitudinal beam envelope [0..1]
    if y >= 0.0:
        t = min(1.0, y / 14.2)
        long_f = math.pow(max(0.0, 1.0 - math.pow(t, 2.35)), 0.62)
    else:
        t = min(1.0, -y / 13.8)
        # Transom stern keeps ~52% width at deck level
        long_f = 1.0 - 0.44 * math.pow(t, 1.75)

    max_hb = 3.82 * long_f  # Total max beam ~7.64 m

    # Vertical cross-section factor (z_rel from -3.3 keel to +4.1 bulwark rail)
    if z_rel <= -3.15:
        return max(0.14, 0.14 * long_f)
    elif z_rel < 0.45:
        # Smooth rounded bilge from keel (-3.15) to max beam (+0.45)
        u = (z_rel + 3.15) / 3.60
        bilge = math.sin(u * math.pi * 0.5) ** 0.72
        # Narrower underwater run near stern
        if y < -6.0:
            pinch = max(0.28, 1.0 - 0.55 * ((-y - 6.0) / 7.8) * (1.0 - u))
            bilge *= pinch
        return max(0.14, max_hb * bilge)
    else:
        # Classic tumblehome (завал бортов внутрь выше ватерлинии)
        u = min(1.0, (z_rel - 0.45) / 3.65)
        tumble = 1.0 - 0.175 * (u ** 1.35)
        # Slight flare right at the extreme bow
        if y > 9.5:
            flare = 0.12 * ((y - 9.5) / 4.7) * u
            tumble += flare
        return max(0.12, max_hb * tumble)


def build_hull_and_decks(cols: dict, mats: dict, ship_root) -> dict:
    log_step("Hull & Decks", "Lofting 18th-c frigate hull, wales, decks, stern gallery & headrails")
    col = cols["COL_Ship_Hull"]

    # Material index order on Hull mesh:
    # 0: Mat_Hull_DarkOak, 1: Mat_Hull_Copper, 2: Mat_Hull_Ochre, 3: Mat_Deck_Teak, 4: Mat_Brass
    hull_mats = [
        mats["Mat_Hull_DarkOak"],
        mats["Mat_Hull_Copper"],
        mats["Mat_Hull_Ochre"],
        mats["Mat_Deck_Teak"],
        mats["Mat_Brass"],
    ]

    # ------------------------------------------------------------------
    # A. Lofted Outer Hull Shell (with tumblehome, sheer & color bands)
    # ------------------------------------------------------------------
    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.new("UVMap")

    # Longitudinal stations from stern transom (-13.6) to stem (+14.0)
    n_y = 34
    y_stations = [-13.6 + (27.6 * i / (n_y - 1)) for i in range(n_y)]

    # Vertical z_rel profile samples (from keel up starboard rail)
    z_profile = [
        -3.25, -2.95, -2.35, -1.60, -0.80, -0.10,
        0.45, 0.92, 1.45, 2.00, 2.48, 2.95, 3.45, 3.92
    ]
    # Add extra quarterdeck/poop height aft
    n_p = len(z_profile)

    rings = []  # Each ring: list of verts going from Port rail -> Keel -> Starboard rail
    for yi, y in enumerate(y_stations):
        sh = hull_sheer_z(y)
        # Extra raised poop/quarterdeck bulwark height aft of y = -3.0
        extra_aft = 0.0
        if y < -3.0:
            extra_aft = 0.85 * min(1.0, (-y - 3.0) / 5.5)
        if y < -8.5:
            extra_aft += 0.55 * min(1.0, (-y - 8.5) / 3.5)
        # Slight raised forecastle bulwark forward of y = 7.5
        extra_fwd = 0.42 * min(1.0, max(0.0, (y - 7.5) / 3.0))

        # Transom rake aft at stern
        rake_y = y
        starboard_pts = []
        for pi, zr in enumerate(z_profile):
            z_actual = zr + sh
            if pi >= n_p - 2:
                z_actual += (extra_aft + extra_fwd) * (0.55 if pi == n_p - 2 else 1.0)
            if yi == 0 and zr > -1.0:
                rake_y = y - 0.22 * (zr + 1.0)
            hb = hull_half_beam(y, zr)
            if yi == n_y - 1:
                hb = min(hb, 0.14)
            starboard_pts.append((hb, rake_y, z_actual))

        # Full symmetric ring: Port top down to keel, then keel up to Starboard top
        ring_verts = []
        for pi in range(n_p - 1, 0, -1):
            hb, ry, za = starboard_pts[pi]
            ring_verts.append(bm.verts.new(Vector((-hb, ry, za))))
        # Keel center
        _, ry0, za0 = starboard_pts[0]
        ring_verts.append(bm.verts.new(Vector((0.0, ry0, za0))))
        for pi in range(1, n_p):
            hb, ry, za = starboard_pts[pi]
            ring_verts.append(bm.verts.new(Vector((hb, ry, za))))
        rings.append(ring_verts)

    n_ring = len(rings[0])
    for yi in range(n_y - 1):
        r0 = rings[yi]
        r1 = rings[yi + 1]
        u0 = yi / (n_y - 1)
        u1 = (yi + 1) / (n_y - 1)
        for ri in range(n_ring - 1):
            v00, v01 = r0[ri], r0[ri + 1]
            v11, v10 = r1[ri + 1], r1[ri]
            f = bm.faces.new((v00, v10, v11, v01))

            # Assign material by vertical band index from keel
            dist_from_keel = abs(ri + 0.5 - (n_p - 1))
            # dist_from_keel in [0.5 .. n_p - 1.5]
            if dist_from_keel < 5.0:
                f.material_index = 1  # Copper underwater
            elif 7.0 <= dist_from_keel < 10.0:
                f.material_index = 2  # Ochre gun-deck stripe (Nelson checker)
            else:
                f.material_index = 0  # Tarred dark oak

            v0 = ri / (n_ring - 1)
            v1 = (ri + 1) / (n_ring - 1)
            f.loops[0][uv_layer].uv = (u0 * 6.0, v0 * 2.0)
            f.loops[1][uv_layer].uv = (u1 * 6.0, v0 * 2.0)
            f.loops[2][uv_layer].uv = (u1 * 6.0, v1 * 2.0)
            f.loops[3][uv_layer].uv = (u0 * 6.0, v1 * 2.0)

    # Cap stern transom (yi = 0) and bow stem (yi = -1)
    f_stern = bm.faces.new(list(reversed(rings[0])))
    f_stern.material_index = 0
    f_bow = bm.faces.new(rings[-1])
    f_bow.material_index = 0

    # Inner bulwark thickness wall along port & starboard rails
    for side in (-1.0, 1.0):
        idx_top = 0 if side < 0 else (n_ring - 1)
        idx_deck = 2 if side < 0 else (n_ring - 3)
        rail_outer = [r[idx_top] for r in rings]
        rail_inner = []
        deck_inner = []
        for yi, r in enumerate(rings):
            p_top = r[idx_top].co
            p_dk = r[idx_deck].co
            in_shift = Vector((-side * 0.28, 0.0, 0.0))
            rail_inner.append(bm.verts.new(p_top + in_shift))
            deck_inner.append(bm.verts.new(p_dk + in_shift))

        for yi in range(n_y - 1):
            if side > 0:
                fc = bm.faces.new((rail_outer[yi], rail_outer[yi + 1], rail_inner[yi + 1], rail_inner[yi]))
                fi = bm.faces.new((rail_inner[yi], rail_inner[yi + 1], deck_inner[yi + 1], deck_inner[yi]))
            else:
                fc = bm.faces.new((rail_outer[yi + 1], rail_outer[yi], rail_inner[yi], rail_inner[yi + 1]))
                fi = bm.faces.new((rail_inner[yi + 1], rail_inner[yi], deck_inner[yi], deck_inner[yi + 1]))
            fc.material_index = 0
            fi.material_index = 0

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    hull_obj = create_mesh_object("Frigate_Hull", bm, col, ship_root, hull_mats, smooth=True)

    # ------------------------------------------------------------------
    # B. Protruding Wales (бархоуты), Keel, Stempost & Rudder
    # ------------------------------------------------------------------
    bm_trim = bmesh.new()
    # Two horizontal protruding dark oak wales along both sides
    for z_wale in (0.65, 2.65):
        for side in (-1.0, 1.0):
            pts_strip = []
            for yi in range(n_y):
                y = y_stations[yi]
                sh = hull_sheer_z(y)
                hb = hull_half_beam(y, z_wale)
                pts_strip.append(Vector((side * (hb + 0.05), y, z_wale + sh)))
            for i in range(len(pts_strip) - 1):
                p0, p1 = pts_strip[i], pts_strip[i + 1]
                mid = (p0 + p1) * 0.5
                d = p1 - p0
                yaw = math.atan2(-d.x, d.y)
                pitch = math.atan2(d.z, math.hypot(d.x, d.y))
                create_box_bm(bm_trim, (0.14, d.length + 0.05, 0.24), mid, (pitch, 0.0, yaw), mat_idx=0)

    # Prominent Keel, Stempost & Sternpost/Rudder
    create_box_bm(bm_trim, (0.36, 26.8, 0.65), (0.0, 0.0, -3.42), mat_idx=0)
    # Curved stempost / knee of the head (княвдигед) flush-joined to bow hull
    stem_pts = [
        Vector((0.0, 12.6, -3.15)),
        Vector((0.0, 13.5, -1.2)),
        Vector((0.0, 14.1, 1.2)),
        Vector((0.0, 15.2, 3.2)),
        Vector((0.0, 16.6, 4.65)),
    ]
    for i in range(len(stem_pts) - 1):
        create_tapered_cylinder_bm(bm_trim, stem_pts[i], stem_pts[i + 1], 0.34, 0.25, 8, True, mat_idx=0)
    # Solid cutwater knee filling gap between hull forefoot and stempost
    create_box_bm(bm_trim, (0.34, 1.9, 5.2), (0.0, 13.45, 0.5), (-0.18, 0.0, 0.0), mat_idx=0)
    create_box_bm(bm_trim, (0.30, 2.2, 2.0), (0.0, 14.6, 3.35), (-0.52, 0.0, 0.0), mat_idx=0)

    # Headrails (решётчатый гальюн) sweeping from bow bulwarks to figurehead
    for side in (-1.0, 1.0):
        for z_off in (0.0, 0.55):
            hr_pts = [
                Vector((side * 1.45, 11.6, 3.8 + z_off)),
                Vector((side * 0.92, 13.8, 4.1 + z_off)),
                Vector((side * 0.40, 15.6, 4.45 + z_off)),
                Vector((side * 0.16, 16.6, 4.72 + z_off * 0.7)),
            ]
            for i in range(len(hr_pts) - 1):
                create_tapered_cylinder_bm(bm_trim, hr_pts[i], hr_pts[i + 1], 0.075, 0.06, 6, True, mat_idx=0)
        # Headrail vertical timber ribs
        for t in (0.25, 0.5, 0.75):
            x_rib = side * (1.45 * (1 - t) + 0.22 * t)
            y_rib = 11.6 * (1 - t) + 16.2 * t
            z_rib = 3.8 * (1 - t) + 4.60 * t
            create_tapered_cylinder_bm(bm_trim, Vector((x_rib, y_rib, z_rib - 0.52)),
                                       Vector((x_rib, y_rib, z_rib + 0.52)), 0.05, 0.05, 6, True, mat_idx=0)

    # Gilded Figurehead (носовое украшение — stylized lion / royal crest)
    create_tapered_cylinder_bm(bm_trim, Vector((0, 16.3, 4.50)), Vector((0, 17.5, 5.20)),
                               0.26, 0.18, 10, True, mat_idx=4)
    res = bmesh.ops.create_icosphere(bm_trim, subdivisions=2, radius=0.28,
                                     matrix=Matrix.Translation((0, 17.6, 5.32)))
    for f in bm_trim.faces:
        if all(v in res["verts"] for v in f.verts):
            f.material_index = 4

    # Rudder at sternpost
    create_box_bm(bm_trim, (0.26, 1.15, 4.4), (0.0, -14.1, -1.25), (0.08, 0.0, 0.0), mat_idx=0)
    create_mesh_object("Frigate_Wales_Keel_Head", bm_trim, col, ship_root, hull_mats, smooth=False)

    # ------------------------------------------------------------------
    # C. Cambered & Sheered Planked Decks (Main, Forecastle, Quarterdeck, Poop)
    # ------------------------------------------------------------------
    bm_deck = bmesh.new()
    uv_d = bm_deck.loops.layers.uv.new("UVMap")

    def add_deck_surface(y_start: float, y_end: float, z_base: float, n_seg_y: int = 16, n_seg_x: int = 10):
        grid = []
        for iy in range(n_seg_y):
            y = y_start + (y_end - y_start) * (iy / (n_seg_y - 1))
            sh = hull_sheer_z(y)
            hb = max(0.35, hull_half_beam(y, z_base) - 0.24)
            row = []
            for ix in range(n_seg_x):
                s = -1.0 + 2.0 * (ix / (n_seg_x - 1))  # -1..+1
                x = s * hb
                # Subtle transverse camber (погибь палубы)
                camber = 0.16 * (1.0 - s * s)
                row.append(bm_deck.verts.new(Vector((x, y, z_base + sh + camber))))
            grid.append(row)
        for iy in range(n_seg_y - 1):
            for ix in range(n_seg_x - 1):
                f = bm_deck.faces.new((grid[iy][ix], grid[iy][ix + 1], grid[iy + 1][ix + 1], grid[iy + 1][ix]))
                f.material_index = 0
                for loop in f.loops:
                    co = loop.vert.co
                    loop[uv_d].uv = (co.x, co.y)

    add_deck_surface(-13.4, 13.4, 2.75, 22, 10)   # Main upper deck
    add_deck_surface(7.6, 13.2, 3.65, 8, 8)       # Forecastle deck
    add_deck_surface(-13.6, -3.2, 3.62, 12, 10)   # Quarterdeck
    add_deck_surface(-13.8, -8.8, 4.35, 8, 10)    # Poop deck

    # Bulkhead steps separating waist from quarterdeck & forecastle
    create_box_bm(bm_deck, (6.0, 0.18, 1.05), (0.0, -3.2, 3.35), mat_idx=1)
    create_box_bm(bm_deck, (5.4, 0.18, 0.95), (0.0, 7.6, 3.45), mat_idx=1)
    create_box_bm(bm_deck, (5.2, 0.18, 0.85), (0.0, -8.8, 4.35), mat_idx=1)

    create_mesh_object("Frigate_Decks", bm_deck, col, ship_root,
                       [mats["Mat_Deck_Teak"], mats["Mat_Hull_DarkOak"]], smooth=False)

    # ------------------------------------------------------------------
    # D. Stern Gallery, Glowing Windows, Gilded Pilasters, Lanterns & Flagstaff
    # ------------------------------------------------------------------
    bm_stern = bmesh.new()
    # Material indices: 0=DarkOak, 1=Brass, 2=Stern_Glass
    stern_mats = [mats["Mat_Hull_DarkOak"], mats["Mat_Brass"], mats["Mat_Stern_Glass"]]

    # Two tiers of stern transom windows
    for tier_z, tier_y, n_win, w_span, h_win in (
        (3.45, -14.22, 6, 4.0, 0.72),
        (4.55, -14.48, 5, 3.5, 0.68),
    ):
        # Gilded decorative cornice above & below window row
        create_box_bm(bm_stern, (w_span + 0.7, 0.22, 0.14), (0.0, tier_y - 0.05, tier_z + h_win * 0.56), (0.21, 0, 0), 1)
        create_box_bm(bm_stern, (w_span + 0.8, 0.26, 0.16), (0.0, tier_y - 0.02, tier_z - h_win * 0.56), (0.21, 0, 0), 1)
        # Window panes + gilded mullions & pilasters
        step_x = w_span / n_win
        for i in range(n_win):
            wx = -w_span * 0.5 + step_x * (i + 0.5)
            # Glowing glass pane
            create_box_bm(bm_stern, (step_x * 0.74, 0.08, h_win * 0.86), (wx, tier_y - 0.08, tier_z), (0.21, 0, 0), 2)
            # Brass window frame & cross mullions
            create_box_bm(bm_stern, (0.05, 0.12, h_win * 0.90), (wx, tier_y - 0.10, tier_z), (0.21, 0, 0), 1)
            create_box_bm(bm_stern, (step_x * 0.78, 0.12, 0.05), (wx, tier_y - 0.10, tier_z), (0.21, 0, 0), 1)
            # Carved pilaster between windows
            px = -w_span * 0.5 + step_x * i
            create_box_bm(bm_stern, (0.14, 0.20, h_win + 0.12), (px, tier_y - 0.08, tier_z), (0.21, 0, 0), 1)
        create_box_bm(bm_stern, (0.14, 0.20, h_win + 0.12), (w_span * 0.5, tier_y - 0.08, tier_z), (0.21, 0, 0), 1)

    # Quarter galleries wrapping port & starboard aft corners (with dark oak mullions & brass trim)
    for side in (-1.0, 1.0):
        for gz, gy in ((3.45, -13.1), (4.52, -13.3)):
            hb = hull_half_beam(gy, gz - hull_sheer_z(gy))
            rot_qg = (0, 0, side * 0.18)
            create_box_bm(bm_stern, (0.34, 1.85, 0.88), (side * (hb + 0.05), gy, gz), rot_qg, 0)
            create_box_bm(bm_stern, (0.10, 1.42, 0.52), (side * (hb + 0.20), gy, gz), rot_qg, 2)
            # Horizontal & vertical mullion bars across quarter gallery glass
            create_box_bm(bm_stern, (0.14, 1.48, 0.05), (side * (hb + 0.22), gy, gz), rot_qg, 1)
            for dy_m in (-0.48, 0.0, 0.48):
                create_box_bm(bm_stern, (0.14, 0.06, 0.58), (side * (hb + 0.22), gy + dy_m, gz), rot_qg, 1)
            create_box_bm(bm_stern, (0.38, 1.95, 0.12), (side * (hb + 0.06), gy, gz + 0.46), rot_qg, 1)
            create_box_bm(bm_stern, (0.38, 1.95, 0.12), (side * (hb + 0.06), gy, gz - 0.46), rot_qg, 1)

    # Ornate arched Taffrail (гакаборт) + Poop railing
    n_arch = 10
    for i in range(n_arch):
        t0 = -1.0 + 2.0 * (i / n_arch)
        t1 = -1.0 + 2.0 * ((i + 1) / n_arch)
        p0 = Vector((t0 * 2.15, -14.68, 5.35 + 0.65 * (1.0 - t0 * t0)))
        p1 = Vector((t1 * 2.15, -14.68, 5.35 + 0.65 * (1.0 - t1 * t1)))
        create_tapered_cylinder_bm(bm_stern, p0, p1, 0.14, 0.14, 8, True, mat_idx=1)

    # 3 Stern Poop Lanterns (кормовые фонари)
    for lx, lz in ((-1.15, 5.95), (0.0, 6.28), (1.15, 5.95)):
        create_tapered_cylinder_bm(bm_stern, Vector((lx, -14.72, lz - 0.35)), Vector((lx, -14.85, lz)), 0.05, 0.05, 6, True, 1)
        create_tapered_cylinder_bm(bm_stern, Vector((lx, -14.88, lz)), Vector((lx, -14.88, lz + 0.52)), 0.14, 0.20, 6, True, 2)
        create_tapered_cylinder_bm(bm_stern, Vector((lx, -14.88, lz + 0.52)), Vector((lx, -14.88, lz + 0.78)), 0.22, 0.03, 6, True, 1)

    # Aft Flagstaff (кормовой флагшток)
    flagstaff_base = Vector((0.0, -14.45, 5.45))
    flagstaff_top = Vector((0.0, -16.85, 11.45))
    create_tapered_cylinder_bm(bm_stern, flagstaff_base, flagstaff_top, 0.095, 0.055, 10, True, mat_idx=0)
    res = bmesh.ops.create_icosphere(bm_stern, subdivisions=1, radius=0.11, matrix=Matrix.Translation(flagstaff_top))
    for f in bm_stern.faces:
        if all(v in res["verts"] for v in f.verts):
            f.material_index = 1

    create_mesh_object("Frigate_Stern_Gallery", bm_stern, col, ship_root, stern_mats, smooth=False)

    # ------------------------------------------------------------------
    # E. Deck Fittings: Hatches, Gratings, Capstan, Wheel, Bitts, Ladders & Longboat
    # ------------------------------------------------------------------
    bm_fit = bmesh.new()
    fit_mats = [mats["Mat_Hull_DarkOak"], mats["Mat_Deck_Teak"], mats["Mat_Brass"], mats["Mat_Hull_Ochre"]]

    # Grated hatches along centerline
    for hy, hl, hw in ((4.5, 2.2, 2.1), (-1.2, 2.5, 2.2), (-5.8, 1.6, 1.8)):
        hz = (3.78 if hy < -3.2 else 2.95) + hull_sheer_z(hy)
        create_box_bm(bm_fit, (hw, hl, 0.24), (0.0, hy, hz), mat_idx=0)
        # Wooden grating bars
        for gx in range(-4, 5):
            create_box_bm(bm_fit, (0.05, hl - 0.16, 0.27), (gx * hw * 0.095, hy, hz + 0.02), mat_idx=1)
        for gy in range(-4, 5):
            create_box_bm(bm_fit, (hw - 0.16, 0.05, 0.27), (0.0, hy + gy * hl * 0.095, hz + 0.02), mat_idx=1)

    # Capstan (шпиль) on quarterdeck
    cap_z = 3.82 + hull_sheer_z(-4.6)
    create_tapered_cylinder_bm(bm_fit, Vector((0, -4.6, cap_z)), Vector((0, -4.6, cap_z + 1.05)), 0.42, 0.34, 12, True, 0)
    create_tapered_cylinder_bm(bm_fit, Vector((0, -4.6, cap_z + 1.05)), Vector((0, -4.6, cap_z + 1.25)), 0.48, 0.45, 12, True, 2)

    # Ship's Wheel (штурвал) & Binnacle on quarterdeck
    wh_y = -7.6
    wh_z = 3.82 + hull_sheer_z(wh_y)
    create_box_bm(bm_fit, (0.95, 0.45, 0.95), (0.0, wh_y + 0.55, wh_z + 0.48), mat_idx=0)  # Binnacle
    create_tapered_cylinder_bm(bm_fit, Vector((0, wh_y - 0.3, wh_z + 0.95)), Vector((0, wh_y + 0.2, wh_z + 0.95)), 0.09, 0.09, 10, True, 0)
    # Wheel rim & 8 spokes
    n_sp = 8
    for i in range(n_sp):
        a0 = 2.0 * math.pi * i / n_sp
        a1 = 2.0 * math.pi * (i + 1) / n_sp
        p_out0 = Vector((0.68 * math.cos(a0), wh_y - 0.25, wh_z + 0.98 + 0.68 * math.sin(a0)))
        p_out1 = Vector((0.68 * math.cos(a1), wh_y - 0.25, wh_z + 0.98 + 0.68 * math.sin(a1)))
        p_tip = Vector((0.86 * math.cos(a0), wh_y - 0.25, wh_z + 0.98 + 0.86 * math.sin(a0)))
        create_tapered_cylinder_bm(bm_fit, Vector((0, wh_y - 0.25, wh_z + 0.98)), p_tip, 0.032, 0.022, 6, True, 1)
        create_tapered_cylinder_bm(bm_fit, p_out0, p_out1, 0.045, 0.045, 6, True, 0)

    # Bitts / Bollards (кнехты) & Companionway Ladders (трапы)
    for side in (-1.0, 1.0):
        for by in (9.5, 6.2, -3.6, -9.2):
            bz = (3.78 if (by < -3.2 or by > 7.6) else 2.92) + hull_sheer_z(by)
            create_box_bm(bm_fit, (0.24, 0.24, 0.85), (side * 1.9, by, bz + 0.35), mat_idx=0)
        # Ladders up to quarterdeck & forecastle
        create_box_bm(bm_fit, (0.75, 0.12, 1.35), (side * 1.45, -2.8, 3.55), (-0.52, 0, 0), mat_idx=1)
        create_box_bm(bm_fit, (0.75, 0.12, 1.25), (side * 1.35, 7.2, 3.60), (0.52, 0, 0), mat_idx=1)

    # Ship's Longboat / Launch (спасательная шлюпка на шкафуте)
    boat_y0, boat_y1 = 0.6, 5.4
    boat_z = 3.25
    # Wooden skids under boat
    create_box_bm(bm_fit, (2.2, 0.18, 0.38), (0.0, 1.6, 3.05), mat_idx=0)
    create_box_bm(bm_fit, (2.2, 0.18, 0.38), (0.0, 4.4, 3.05), mat_idx=0)
    n_by, n_bp = 12, 7
    boat_rings = []
    for iy in range(n_by):
        t = iy / (n_by - 1)
        y = boat_y0 + (boat_y1 - boat_y0) * t
        s_len = math.sin(t * math.pi) ** 0.65
        bw = 0.92 * s_len
        ring = []
        for ip in range(n_bp):
            a = -math.pi * 0.5 + math.pi * (ip / (n_bp - 1))
            x = bw * math.sin(a)
            z = boat_z + 0.72 * (1.0 - math.cos(a))
            ring.append(bm_fit.verts.new(Vector((x, y, z))))
        boat_rings.append(ring)
    for iy in range(n_by - 1):
        for ip in range(n_bp - 1):
            f = bm_fit.faces.new((boat_rings[iy][ip], boat_rings[iy + 1][ip],
                                  boat_rings[iy + 1][ip + 1], boat_rings[iy][ip + 1]))
            f.material_index = 3 if (ip == 0 or ip == n_bp - 2) else 1
    # Boat thwarts (benches)
    for ty in (1.5, 2.5, 3.5, 4.4):
        create_box_bm(bm_fit, (1.55, 0.24, 0.06), (0.0, ty, boat_z + 0.56), mat_idx=1)

    create_mesh_object("Frigate_Deck_Fittings", bm_fit, col, ship_root, fit_mats, smooth=False)

    return {
        "flagstaff_base": flagstaff_base,
        "flagstaff_top": flagstaff_top,
    }


# ==============================================================================
# 5. ORDNANCE (GUNPORTS, HINGED LIDS, CARRIAGES & CANNONS)
# ==============================================================================
def build_ordnance(cols: dict, mats: dict, ship_root) -> None:
    log_step("Ordnance", "Creating gunports, hinged lids, carriages & cast-iron cannons")
    col = cols["COL_Ship_Ordnance"]

    bm = bmesh.new()
    # 0: Mat_Cannon_Iron, 1: Mat_Hull_DarkOak, 2: Mat_Hull_Ochre
    ord_mats = [mats["Mat_Cannon_Iron"], mats["Mat_Hull_DarkOak"], mats["Mat_Hull_Ochre"]]

    def add_cannon_and_port(x_hull: float, y: float, z: float, normal_dir: Vector, add_lid: bool = True):
        n_xy = Vector((normal_dir.x, normal_dir.y, 0.0)).normalized()
        yaw = math.atan2(n_xy.y, n_xy.x)
        # Port recess frame (dark interior backing)
        port_center = Vector((x_hull, y, z))
        create_box_bm(bm, (0.28, 0.78, 0.76), port_center - n_xy * 0.04, (0.0, 0.0, yaw), mat_idx=0)
        # Outer dark oak frame surround
        create_box_bm(bm, (0.14, 0.90, 0.10), port_center + Vector((0, 0, 0.40)), (0.0, 0.0, yaw), mat_idx=1)
        create_box_bm(bm, (0.14, 0.90, 0.10), port_center + Vector((0, 0, -0.40)), (0.0, 0.0, yaw), mat_idx=1)

        # Open hinged gunport lid swung upward (~72 deg)
        if add_lid:
            lid_pivot = port_center + n_xy * 0.08 + Vector((0, 0, 0.40))
            lid_center = lid_pivot + n_xy * 0.36 + Vector((0, 0, 0.15))
            rot_y_tilt = -0.35 if n_xy.x > 0 else 0.35
            create_box_bm(bm, (0.72, 0.78, 0.09), lid_center, (0.0, rot_y_tilt, yaw), mat_idx=1)
            # Iron hinge straps on lid
            create_box_bm(bm, (0.64, 0.06, 0.11), lid_center + Vector((0, 0.22, 0)), (0.0, rot_y_tilt, yaw), mat_idx=0)
            create_box_bm(bm, (0.64, 0.06, 0.11), lid_center + Vector((0, -0.22, 0)), (0.0, rot_y_tilt, yaw), mat_idx=0)

        # Naval wooden gun carriage inside port
        create_box_bm(bm, (0.90, 0.54, 0.38), port_center - n_xy * 0.55 - Vector((0, 0, 0.18)), (0.0, 0.0, yaw), mat_idx=2)

        # Detailed turned cast-iron cannon barrel protruding outside hull
        p_breech = port_center - n_xy * 0.75
        p_mid = port_center + n_xy * 0.35
        p_neck = port_center + n_xy * 0.88
        p_muzzle = port_center + n_xy * 1.04
        # Cascabel knob (винград)
        create_tapered_cylinder_bm(bm, p_breech - n_xy * 0.16, p_breech, 0.06, 0.14, 8, True, 0)
        # Main tapered chase
        create_tapered_cylinder_bm(bm, p_breech, p_mid, 0.17, 0.135, 10, False, 0)
        create_tapered_cylinder_bm(bm, p_mid, p_neck, 0.132, 0.105, 10, False, 0)
        # Muzzle swell (дульное утолщение)
        create_tapered_cylinder_bm(bm, p_neck, p_muzzle, 0.138, 0.115, 10, True, 0)

    # Main gun-deck battery: 11 ports per side along the ochre stripe
    gun_y_positions = [-10.8 + i * 2.08 for i in range(11)]
    for side in (-1.0, 1.0):
        for y in gun_y_positions:
            z_rel = 1.72
            z = z_rel + hull_sheer_z(y)
            hb = hull_half_beam(y, z_rel)
            add_cannon_and_port(side * hb, y, z, Vector((side, 0.0, 0.0)), add_lid=True)

    # Upper deck (quarterdeck & forecastle) lighter cannons (5 per side)
    upper_y = [-8.2, -5.8, -3.8, 8.8, 10.6]
    for side in (-1.0, 1.0):
        for y in upper_y:
            z_rel = 3.25
            z = z_rel + hull_sheer_z(y) + (0.65 if y < -3.2 else 0.32)
            hb = hull_half_beam(y, z_rel)
            add_cannon_and_port(side * hb, y, z, Vector((side, 0.0, 0.0)), add_lid=False)

    # 2 Stern chase ports + 2 Bow chase cannons
    for sx in (-1.25, 1.25):
        add_cannon_and_port(sx, -13.95, 2.55, Vector((0.0, -1.0, 0.0)), add_lid=True)
    for bx in (-1.05, 1.05):
        add_cannon_and_port(bx, 12.6, 3.65, Vector((bx * 0.35, 1.0, 0.0)), add_lid=False)

    create_mesh_object("Frigate_Ordnance", bm, col, ship_root, ord_mats, smooth=False)


# ==============================================================================
# 6. MASTS, FIGHTING TOPS, YARDS, BOWSPRIT, GAFF & BOOM
# ==============================================================================
def build_masts_and_yards(cols: dict, mats: dict, ship_root) -> dict:
    log_step("Masts & Yards", "Constructing 3 raked masts, tops, crosstrees, bowsprit & braced yards")
    col = cols["COL_Ship_Masts_Yards"]

    bm = bmesh.new()
    # 0: Mat_Hull_DarkOak (lower/trim), 1: Mat_Deck_Teak (natural spar wood), 2: Mat_Cannon_Iron (bands)
    spar_mats = [mats["Mat_Hull_DarkOak"], mats["Mat_Deck_Teak"], mats["Mat_Cannon_Iron"]]

    brace_rad = math.radians(CONFIG["YARD_BRACE_DEG"])
    yard_axis = Vector((math.cos(brace_rad), math.sin(brace_rad), 0.0)).normalized()
    # Forward-billow normal perpendicular to yard_axis (pointing forward-port)
    sail_fwd = Vector((-math.sin(brace_rad), math.cos(brace_rad), 0.0)).normalized()

    rig_info = {
        "masts": {},
        "yards": [],
        "yard_axis": yard_axis,
        "sail_fwd": sail_fwd,
    }

    # Mast specs: (name, y_base, z_base, rake_deg, lower_h, top_h, topgal_h, r_base, yards_spec)
    # yards_spec: list of (yard_name, z_frac_total, half_len, r_center, is_course)
    mast_specs = [
        (
            "Fore", 8.2, 2.75, 2.2, 10.6, 6.8, 5.2, 0.34,
            [
                ("Fore_Course", 0.43, 7.2, 0.16, True),
                ("Fore_Topsail", 0.69, 5.6, 0.13, False),
                ("Fore_Topgallant", 0.86, 3.9, 0.095, False),
                ("Fore_Royal", 0.96, 2.5, 0.065, False),
            ],
        ),
        (
            "Main", -0.6, 2.75, 3.2, 12.2, 8.0, 6.4, 0.40,
            [
                ("Main_Course", 0.42, 8.4, 0.19, True),
                ("Main_Topsail", 0.68, 6.5, 0.15, False),
                ("Main_Topgallant", 0.85, 4.5, 0.105, False),
                ("Main_Royal", 0.955, 2.9, 0.07, False),
            ],
        ),
        (
            "Mizzen", -8.6, 3.70, 4.5, 8.8, 5.8, 4.4, 0.27,
            [
                ("Mizzen_Crossjack", 0.44, 5.2, 0.12, True),
                ("Mizzen_Topsail", 0.70, 3.9, 0.095, False),
                ("Mizzen_Topgallant", 0.88, 2.6, 0.065, False),
            ],
        ),
    ]

    for m_name, y0, z0, rake_deg, h_low, h_top, h_tg, r0, yards_spec in mast_specs:
        rake = math.radians(rake_deg)
        dir_vec = Vector((0.0, -math.sin(rake), math.cos(rake))).normalized()
        p_base = Vector((0.0, y0, z0))
        total_h = h_low + h_top + h_tg

        # 1) Lower mast (with slight overlap into topmast)
        p_low_top = p_base + dir_vec * (h_low + 0.9)
        create_tapered_cylinder_bm(bm, p_base, p_low_top, r0, r0 * 0.72, 14, True, mat_idx=1)
        # Iron/rope woolding bands along lower mast
        for frac in (0.20, 0.40, 0.60, 0.80):
            pb = p_base + dir_vec * (h_low * frac)
            rb = r0 * (1.0 - 0.24 * frac) + 0.03
            create_tapered_cylinder_bm(bm, pb - dir_vec * 0.14, pb + dir_vec * 0.14, rb, rb, 14, True, mat_idx=2)

        # Fighting Top (марсовая площадка) at height h_low
        p_top_plat = p_base + dir_vec * h_low
        top_w = r0 * 7.8
        top_l = r0 * 6.2
        create_box_bm(bm, (top_w, top_l, 0.16), p_top_plat, (rake, 0.0, 0.0), mat_idx=0)
        # Top railing posts & aft rail
        create_box_bm(bm, (top_w * 0.94, 0.08, 0.10), p_top_plat + Vector((0, -top_l * 0.45, 0.62)), (rake, 0, 0), 0)
        for sx in (-0.45, -0.15, 0.15, 0.45):
            create_box_bm(bm, (0.07, 0.07, 0.62), p_top_plat + Vector((sx * top_w, -top_l * 0.45, 0.31)), (rake, 0, 0), 0)
        # Doubling cap (эзельгофт)
        create_box_bm(bm, (r0 * 1.9, r0 * 2.9, 0.26), p_low_top, (rake, 0, 0), mat_idx=0)

        # 2) Topmast (стеньга), offset slightly forward of lower masthead
        fwd_off = Vector((0.0, r0 * 0.95, 0.0))
        p_tm_base = p_top_plat + fwd_off - dir_vec * 0.35
        p_tm_top = p_top_plat + fwd_off + dir_vec * (h_top + 0.65)
        create_tapered_cylinder_bm(bm, p_tm_base, p_tm_top, r0 * 0.60, r0 * 0.38, 12, True, mat_idx=1)

        # Crosstrees (салинги) at h_low + h_top
        p_ct = p_top_plat + fwd_off + dir_vec * h_top
        ct_w = r0 * 5.0
        create_box_bm(bm, (ct_w, 0.16, 0.12), p_ct + Vector((0, -0.22, 0)), (rake, 0, 0), mat_idx=0)
        create_box_bm(bm, (ct_w, 0.16, 0.12), p_ct + Vector((0, 0.22, 0)), (rake, 0, 0), mat_idx=0)
        create_box_bm(bm, (r0 * 1.4, r0 * 2.2, 0.20), p_tm_top, (rake, 0, 0), mat_idx=0)

        # 3) Topgallant / Royal mast (брам-стеньга)
        fwd_off2 = Vector((0.0, r0 * 1.55, 0.0))
        p_tg_base = p_ct + Vector((0.0, r0 * 0.60, 0.0)) - dir_vec * 0.2
        p_truck = p_base + fwd_off2 + dir_vec * total_h
        create_tapered_cylinder_bm(bm, p_tg_base, p_truck, r0 * 0.34, r0 * 0.14, 10, True, mat_idx=1)
        # Masthead truck (клотик)
        create_tapered_cylinder_bm(bm, p_truck, p_truck + dir_vec * 0.18, r0 * 0.28, r0 * 0.22, 10, True, mat_idx=0)

        rig_info["masts"][m_name] = {
            "base": p_base,
            "dir": dir_vec,
            "top_plat": p_top_plat,
            "top_w": top_w,
            "crosstrees": p_ct,
            "ct_w": ct_w,
            "truck": p_truck,
            "total_h": total_h,
            "r0": r0,
            "yards": [],
        }

        # Horizontal braced yards (реи)
        for y_name, zf, half_len, r_y, is_course in yards_spec:
            h_cur = total_h * zf
            y_off = fwd_off if h_cur > h_low else Vector((0, 0, 0))
            if h_cur > h_low + h_top:
                y_off = fwd_off2
            y_center = p_base + y_off + dir_vec * h_cur + sail_fwd * (r0 * 0.95 + r_y)
            p_port = y_center - yard_axis * half_len
            p_stbd = y_center + yard_axis * half_len
            # Tapered two-half yard (thickest at slings, slim at yardarms)
            create_tapered_cylinder_bm(bm, y_center, p_stbd, r_y, r_y * 0.44, 10, True, mat_idx=0)
            create_tapered_cylinder_bm(bm, y_center, p_port, r_y, r_y * 0.44, 10, True, mat_idx=0)

            y_rec = {
                "name": y_name,
                "mast": m_name,
                "center": y_center,
                "port": p_port,
                "stbd": p_stbd,
                "half_len": half_len,
                "is_course": is_course,
            }
            rig_info["masts"][m_name]["yards"].append(y_rec)
            rig_info["yards"].append(y_rec)

    # Mizzen Spanker Boom (гик) & Gaff (гафель)
    miz = rig_info["masts"]["Mizzen"]
    p_boom_in = miz["base"] + miz["dir"] * 2.15 + Vector((0, -0.35, 0))
    # Slight swing to port to match wind angle
    spanker_dir = Vector((-math.sin(brace_rad) * 0.55, -math.cos(brace_rad * 0.5), 0.08)).normalized()
    p_boom_out = p_boom_in + spanker_dir * 8.4
    create_tapered_cylinder_bm(bm, p_boom_in, p_boom_out, 0.13, 0.09, 10, True, mat_idx=1)

    p_gaff_in = miz["base"] + miz["dir"] * 7.8 + Vector((0, -0.32, 0))
    gaff_dir = Vector((-math.sin(brace_rad) * 0.50, -math.cos(brace_rad * 0.5), 0.52)).normalized()
    p_gaff_out = p_gaff_in + gaff_dir * 6.4
    create_tapered_cylinder_bm(bm, p_gaff_in, p_gaff_out, 0.11, 0.07, 10, True, mat_idx=1)
    rig_info["spanker"] = {
        "boom_in": p_boom_in,
        "boom_out": p_boom_out,
        "gaff_in": p_gaff_in,
        "gaff_out": p_gaff_out,
    }

    # Bowsprit (бушприт), Jibboom (утлегарь), Dolphin Striker & Spritsail Yard
    bs_base = Vector((0.0, 11.4, 3.95))
    bs_dir = Vector((0.0, math.cos(math.radians(23.5)), math.sin(math.radians(23.5)))).normalized()
    bs_cap = bs_base + bs_dir * 9.8
    jb_tip = bs_base + bs_dir * 16.2 + Vector((0.0, 0.0, 0.18))
    create_tapered_cylinder_bm(bm, bs_base, bs_cap, 0.36, 0.24, 14, True, mat_idx=1)
    create_box_bm(bm, (0.48, 0.45, 0.62), bs_cap, (math.radians(23.5), 0, 0), mat_idx=0)
    create_tapered_cylinder_bm(bm, bs_cap - bs_dir * 1.4 + Vector((0, 0, 0.22)), jb_tip, 0.19, 0.09, 10, True, mat_idx=1)

    # Dolphin striker (мартин-гик)
    ds_tip = bs_cap + Vector((0.0, 0.35, -2.6))
    create_tapered_cylinder_bm(bm, bs_cap, ds_tip, 0.08, 0.045, 8, True, mat_idx=0)

    # Spritsail yard under bowsprit
    spy_c = bs_base + bs_dir * 8.4 + Vector((0, 0, -0.35))
    create_tapered_cylinder_bm(bm, spy_c - yard_axis * 4.2, spy_c + yard_axis * 4.2, 0.09, 0.05, 8, True, mat_idx=0)

    rig_info["bowsprit"] = {
        "base": bs_base,
        "cap": bs_cap,
        "tip": jb_tip,
        "dir": bs_dir,
        "dolphin_tip": ds_tip,
    }

    create_mesh_object("Frigate_Masts_Yards", bm, col, ship_root, spar_mats, smooth=True)
    return rig_info


# ==============================================================================
# 7. PROCEDURAL BILLOWING SAILS (SQUARE, HEADSAILS & SPANKER) + WIND ANIMATION
# ==============================================================================
def _add_wind_breathing_modifier(obj, wind_empty, wind_tex, vg_name: str, strength: float = 0.24) -> None:
    mod = obj.modifiers.new(name="Wind_Billow_Displace", type='DISPLACE')
    mod.texture = wind_tex
    mod.texture_coords = 'OBJECT'
    mod.texture_coords_object = wind_empty
    mod.direction = 'NORMAL'
    mod.vertex_group = vg_name
    mod.strength = strength * CONFIG["WIND_STRENGTH"]
    mod.mid_level = 0.5


def _build_square_sail(name: str, top_port: Vector, top_stbd: Vector,
                       bot_port: Vector, bot_stbd: Vector, billow_dir: Vector,
                       belly_depth: float, roach_lift: float, col, ship_root,
                       mat_sail, wind_empty, wind_tex, nx: int = 24, ny: int = 26) -> dict:
    """Create dense wind-billowed square sail quad grid with UV seams & vertex weights."""
    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.new("UVMap")

    grid = []
    weights = []
    for j in range(ny):
        v = j / (ny - 1)  # 0 at head (yard), 1 at foot (bottom)
        row = []
        for i in range(nx):
            u = i / (nx - 1)  # 0 port, 1 starboard
            p_top = top_port.lerp(top_stbd, u)
            p_bot = bot_port.lerp(bot_stbd, u)
            p = p_top.lerp(p_bot, v)

            # Roach arch at foot of sail (especially on lower courses so hull reads cleanly)
            arch = math.sin(u * math.pi) * (v ** 1.6) * roach_lift
            p.z += arch

            # Asymmetric wind belly (slightly fuller leeward)
            asym = 1.0 + 0.14 * (u - 0.5)
            bell = (math.sin(u * math.pi) ** 0.82) * (math.sin(v * math.pi) ** 0.72) * asym
            # Subtle vertical gore scallops along cloth panels
            panel_scallop = 0.035 * abs(math.sin(u * math.pi * 7.0)) * math.sin(v * math.pi)
            p += billow_dir * (belly_depth * bell + panel_scallop)

            # Subtle leech edge curl inward
            edge_tuck = 0.08 * (1.0 - math.sin(u * math.pi)) * math.sin(v * math.pi)
            p -= billow_dir * edge_tuck

            vert = bm.verts.new(p)
            row.append(vert)
            # Vertex group weight: pinned (0.0) at yard (v=0) and lower corners (clews)
            corner_pin = min(1.0, math.hypot(min(u, 1.0 - u) * 3.5, (1.0 - v) * 3.5))
            w = (math.sin(v * math.pi) ** 0.75) * (0.25 + 0.75 * math.sin(u * math.pi)) * corner_pin
            weights.append(w)
        grid.append(row)

    for j in range(ny - 1):
        for i in range(nx - 1):
            f = bm.faces.new((grid[j][i], grid[j][i + 1], grid[j + 1][i + 1], grid[j + 1][i]))
            f.material_index = 0
            u0, u1 = i / (nx - 1), (i + 1) / (nx - 1)
            v0, v1 = j / (ny - 1), (j + 1) / (ny - 1)
            f.loops[0][uv_layer].uv = (u0, 1.0 - v0)
            f.loops[1][uv_layer].uv = (u1, 1.0 - v0)
            f.loops[2][uv_layer].uv = (u1, 1.0 - v1)
            f.loops[3][uv_layer].uv = (u0, 1.0 - v1)

    obj = create_mesh_object(name, bm, col, ship_root, mat_sail, smooth=True)
    vg = obj.vertex_groups.new(name="Sail_Billow")
    for idx, w in enumerate(weights):
        vg.add([idx], w, 'REPLACE')
    _add_wind_breathing_modifier(obj, wind_empty, wind_tex, "Sail_Billow", strength=0.22)

    return {"clew_port": bot_port, "clew_stbd": bot_stbd}


def _build_triangular_sail(name: str, p_head: Vector, p_tack: Vector, p_clew: Vector,
                           belly_dir: Vector, belly_depth: float, col, ship_root,
                           mat_sail, wind_empty, wind_tex, nu: int = 22, nv: int = 24) -> None:
    """Create dense wind-curved triangular jib/staysail mesh."""
    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.new("UVMap")

    grid = []
    weights = []
    for j in range(nv):
        v = j / (nv - 1)  # 0 at head -> 1 along foot (tack to clew)
        p_luff = p_head.lerp(p_tack, v)
        p_leech = p_head.lerp(p_clew, v)
        row = []
        for i in range(nu):
            u = i / (nu - 1)  # 0 along luff (stay) -> 1 along leech
            # Keep tiny non-zero width at head apex to avoid degenerate normals
            eff_u = u * max(0.02, v)
            p = p_luff.lerp(p_leech, u)
            bell = math.sin(u * math.pi) * math.sin(v * math.pi) * (0.35 + 0.65 * v)
            p += belly_dir * (belly_depth * bell)
            row.append(bm.verts.new(p))
            w = math.sin(u * math.pi) * (math.sin(v * math.pi) ** 0.85) * (0.2 + 0.8 * eff_u)
            weights.append(w)
        grid.append(row)

    for j in range(nv - 1):
        for i in range(nu - 1):
            f = bm.faces.new((grid[j][i], grid[j][i + 1], grid[j + 1][i + 1], grid[j + 1][i]))
            f.material_index = 0
            u0, u1 = i / (nu - 1), (i + 1) / (nu - 1)
            v0, v1 = j / (nv - 1), (j + 1) / (nv - 1)
            f.loops[0][uv_layer].uv = (u0, 1.0 - v0)
            f.loops[1][uv_layer].uv = (u1, 1.0 - v0)
            f.loops[2][uv_layer].uv = (u1, 1.0 - v1)
            f.loops[3][uv_layer].uv = (u0, 1.0 - v1)

    obj = create_mesh_object(name, bm, col, ship_root, mat_sail, smooth=True)
    vg = obj.vertex_groups.new(name="Sail_Billow")
    for idx, w in enumerate(weights):
        vg.add([idx], w, 'REPLACE')
    _add_wind_breathing_modifier(obj, wind_empty, wind_tex, "Sail_Billow", strength=0.26)


def build_sails(cols: dict, mats: dict, ship_root, rig_info: dict) -> list:
    log_step("Sails", "Generating billowing square sails, headsails & mizzen spanker")
    col = cols["COL_Ship_Sails"]
    mat_sail = mats["Mat_Sail_Canvas"]

    # Shared animated wind texture + controller empty for sail breathing
    wind_empty = bpy.data.objects.new("Wind_Tex_Controller", None)
    wind_empty.empty_display_size = 0.5
    link_obj(wind_empty, col, ship_root)
    wind_empty.location = (0.0, 0.0, 0.0)
    wind_empty.keyframe_insert(data_path="location", frame=1)
    wind_empty.location = (-18.0 * CONFIG["WIND_STRENGTH"], 26.0 * CONFIG["WIND_STRENGTH"], 6.0)
    wind_empty.keyframe_insert(data_path="location", frame=CONFIG["TOTAL_FRAMES"])
    if wind_empty.animation_data and wind_empty.animation_data.action:
        for fc in wind_empty.animation_data.action.fcurves:
            for kp in fc.keyframe_points:
                kp.interpolation = 'LINEAR'

    wind_tex = bpy.data.textures.new("Sail_Wind_Clouds", type='CLOUDS')
    wind_tex.noise_scale = 2.8
    wind_tex.noise_depth = 3

    sail_fwd = rig_info["sail_fwd"]
    yard_axis = rig_info["yard_axis"]
    sail_clews = []

    for m_name, m_data in rig_info["masts"].items():
        yards = m_data["yards"]
        for idx, y_rec in enumerate(yards):
            # Mizzen crossjack typically carries no square course (spanker sits behind it)
            if y_rec["name"] == "Mizzen_Crossjack":
                continue

            head_half = y_rec["half_len"] * 0.90
            top_port = y_rec["center"] - yard_axis * head_half - Vector((0, 0, 0.12))
            top_stbd = y_rec["center"] + yard_axis * head_half - Vector((0, 0, 0.12))

            if y_rec["is_course"]:
                # Lower courses: gracefully arched/partly clewed so gunports & hull shine
                drop = 4.9 if m_name == "Main" else 4.3
                foot_half = head_half * 0.96
                roach = 1.45
                belly = 1.65
            else:
                # Upper square sails drop almost to the yard below, wider at foot (classic trapezoid)
                prev_yard = yards[idx - 1]
                drop = max(2.2, (y_rec["center"].z - prev_yard["center"].z) * 0.88)
                foot_half = min(prev_yard["half_len"] * 0.90, head_half * 1.24)
                roach = 0.42
                belly = max(0.65, drop * 0.28)

            bot_center = y_rec["center"] - Vector((0, 0, drop)) + sail_fwd * 0.35
            bot_port = bot_center - yard_axis * foot_half
            bot_stbd = bot_center + yard_axis * foot_half

            clews = _build_square_sail(
                f"Sail_{y_rec['name']}", top_port, top_stbd, bot_port, bot_stbd,
                sail_fwd, belly, roach, col, ship_root, mat_sail, wind_empty, wind_tex
            )
            sail_clews.append((y_rec["name"], clews["clew_port"], clews["clew_stbd"]))

    # 3 Triangular Headsails (Fore staysail, Inner jib, Outer jib) between Foremast & Bowsprit
    fore = rig_info["masts"]["Fore"]
    bs = rig_info["bowsprit"]
    jib_belly_dir = Vector((-0.88, 0.44, 0.08)).normalized()

    jib_specs = [
        (
            "Sail_Fore_Staysail",
            fore["top_plat"] + Vector((0, 0.45, 0.4)),
            bs["base"] + bs["dir"] * 5.2 + Vector((0, 0, 0.3)),
            Vector((-1.55, 8.8, 6.2)),
            1.15,
        ),
        (
            "Sail_Inner_Jib",
            fore["crosstrees"] + Vector((0, 0.4, -1.0)),
            bs["cap"] + Vector((0, 0.3, 0.35)),
            Vector((-2.1, 11.4, 7.6)),
            1.45,
        ),
        (
            "Sail_Outer_Jib",
            fore["crosstrees"] + Vector((0, 0.45, 0.7)),
            bs["tip"] - bs["dir"] * 0.6 + Vector((0, 0, 0.25)),
            Vector((-2.5, 14.5, 9.2)),
            1.55,
        ),
    ]
    for j_name, p_h, p_t, p_c, b_d in jib_specs:
        _build_triangular_sail(j_name, p_h, p_t, p_c, jib_belly_dir, b_d,
                               col, ship_root, mat_sail, wind_empty, wind_tex)

    # Trapezoidal Mizzen Spanker (бизань-парус) between Gaff & Boom
    sp = rig_info["spanker"]
    sp_belly = Vector((-0.92, 0.32, 0.05)).normalized()
    _build_square_sail(
        "Sail_Mizzen_Spanker",
        sp["gaff_in"] + Vector((0, -0.1, -0.1)),
        sp["gaff_out"] + Vector((0, 0, -0.1)),
        sp["boom_in"] + Vector((0, -0.1, 0.2)),
        sp["boom_out"] + Vector((0, 0, 0.2)),
        sp_belly, 1.25, 0.12, col, ship_root, mat_sail, wind_empty, wind_tex, nx=20, ny=22
    )

    return sail_clews


# ==============================================================================
# 8. STANDING & RUNNING RIGGING (SHROUDS, RATLINES, STAYS, BRACES & SHEETS)
# ==============================================================================
def build_rigging(cols: dict, mats: dict, ship_root, rig_info: dict, sail_clews: list) -> None:
    log_step("Rigging", "Building shrouds, ratline ladders, stays, backstays, braces & sheets")
    col = cols["COL_Ship_Rigging"]
    mat_rope = mats["Mat_Rope_Hemp"]

    heavy_stays = []     # 0.058 m
    medium_shrouds = []  # 0.032 m
    thin_running = []    # 0.018 m (ratlines, braces, lifts, sheets)

    # Channels (руслени) & Shrouds + Ratlines for all 3 masts
    bm_chan = bmesh.new()
    mast_channel_x = {"Fore": (8.2, 6, 3.3), "Main": (-0.6, 7, 3.8), "Mizzen": (-8.6, 5, 2.8)}

    for m_name, m_data in rig_info["masts"].items():
        my, n_shrouds, span = mast_channel_x[m_name]
        z_chan = 2.68 + hull_sheer_z(my) + (0.65 if m_name == "Mizzen" else 0.0)
        hb_mid = hull_half_beam(my, 2.68)

        for side in (-1.0, 1.0):
            # External wooden channel ledge
            create_box_bm(bm_chan, (0.52, span + 0.4, 0.14), (side * (hb_mid + 0.16), my - span * 0.32, z_chan), mat_idx=0)

            top_anchor = m_data["top_plat"] + Vector((side * 0.35, 0.0, -0.18))
            shroud_bases = []
            for i in range(n_shrouds):
                sy = my + 0.25 - span * (i / max(1, n_shrouds - 1))
                shb = hull_half_beam(sy, 2.68) + 0.32
                sz = 2.68 + hull_sheer_z(sy) + (0.65 if m_name == "Mizzen" else 0.0)
                p_bot = Vector((side * shb, sy, sz))
                p_top = top_anchor + Vector((0.0, -0.12 * i, 0.0))
                medium_shrouds.append([p_bot, p_top])
                shroud_bases.append((p_bot, p_top))

            # Horizontal Ratlines (выбленки) ladder rungs across shrouds
            n_rungs = 16 if m_name != "Mizzen" else 12
            for r in range(1, n_rungs):
                f = r / n_rungs
                rung_pts = [p0.lerp(p1, f) for (p0, p1) in shroud_bases]
                thin_running.append(rung_pts)

            # Topmast shrouds from fighting top edge up to crosstrees
            for i in range(4):
                ty = -0.75 + 0.50 * i
                p_low = m_data["top_plat"] + Vector((side * (m_data["top_w"] * 0.46), ty, 0.08))
                p_hi = m_data["crosstrees"] + Vector((side * 0.22, ty * 0.25, -0.10))
                medium_shrouds.append([p_low, p_hi])

            # Topgallant shrouds & Backstays (фордуны) down to aft channel
            p_aft_chan = Vector((side * (hull_half_beam(my - span - 0.8, 2.68) + 0.30),
                                 my - span - 0.8, z_chan))
            medium_shrouds.append([p_aft_chan, m_data["crosstrees"] + Vector((side * 0.25, 0, 0))])
            thin_running.append([p_aft_chan + Vector((0, -0.5, 0)), m_data["truck"] - Vector((0, 0, 0.45))])

    create_mesh_object("Frigate_Channels", bm_chan, cols["COL_Ship_Hull"], ship_root,
                       mats["Mat_Hull_DarkOak"], smooth=False)

    # Heavy Stays (штаги) connecting masts and bowsprit
    fore = rig_info["masts"]["Fore"]
    main = rig_info["masts"]["Main"]
    miz = rig_info["masts"]["Mizzen"]
    bs = rig_info["bowsprit"]

    heavy_stays.extend([
        [fore["top_plat"] + Vector((0, 0.3, -0.2)), bs["base"] + bs["dir"] * 5.2],
        [fore["crosstrees"], bs["cap"]],
        [fore["truck"] - Vector((0, 0, 0.5)), bs["tip"]],
        [main["top_plat"] + Vector((0, 0.3, -0.2)), fore["base"] + Vector((0, 0.4, 1.2))],
        [main["crosstrees"], fore["top_plat"] + Vector((0, 0.2, 0.2))],
        [main["truck"] - Vector((0, 0, 0.5)), fore["crosstrees"]],
        [miz["top_plat"] + Vector((0, 0.2, -0.2)), main["base"] + Vector((0, -0.3, 1.6))],
        [miz["crosstrees"], main["top_plat"] + Vector((0, -0.2, 0.2))],
        [miz["truck"] - Vector((0, 0, 0.4)), main["crosstrees"]],
        # Bobstays & martingale stays under bowsprit
        [Vector((0, 14.6, 0.6)), bs["cap"]],
        [Vector((0, 14.9, 1.4)), bs["dolphin_tip"]],
        [bs["dolphin_tip"], bs["tip"]],
    ])

    # Running Rigging: Lifts (топенанты) & Braces (брасы) on all yards
    for y_rec in rig_info["yards"]:
        m_data = rig_info["masts"][y_rec["mast"]]
        # Lifts from yardarms up toward masthead above the yard
        lift_apex = Vector((0.0, y_rec["center"].y - 0.2, min(m_data["truck"].z - 0.2, y_rec["center"].z + 4.2)))
        thin_running.append([y_rec["port"], lift_apex])
        thin_running.append([y_rec["stbd"], lift_apex])

        # Braces leading aft to next mast or quarterdeck bulwark
        if y_rec["mast"] == "Fore":
            brace_tgt_p = Vector((-1.4, main["base"].y, min(y_rec["center"].z - 2.0, main["crosstrees"].z)))
            brace_tgt_s = Vector((1.4, main["base"].y, min(y_rec["center"].z - 2.0, main["crosstrees"].z)))
        elif y_rec["mast"] == "Main":
            brace_tgt_p = Vector((-2.4, miz["base"].y - 1.5, 4.8))
            brace_tgt_s = Vector((2.4, miz["base"].y - 1.5, 4.8))
        else:
            brace_tgt_p = Vector((-1.8, -13.4, 5.2))
            brace_tgt_s = Vector((1.8, -13.4, 5.2))
        thin_running.append([y_rec["port"], brace_tgt_p])
        thin_running.append([y_rec["stbd"], brace_tgt_s])

    # Sail Sheets (шкоты) from sail lower clews to deck/lower yards
    for s_name, cp, cs in sail_clews:
        thin_running.append([cp, Vector((cp.x * 0.72, cp.y - 1.6, max(3.2, cp.z - 2.6)))])
        thin_running.append([cs, Vector((cs.x * 0.72, cs.y - 1.6, max(3.2, cs.z - 2.6)))])

    create_rope_curve_object("Rigging_Heavy_Stays", heavy_stays, 0.056, col, ship_root, mat_rope)
    create_rope_curve_object("Rigging_Shrouds", medium_shrouds, 0.030, col, ship_root, mat_rope)
    create_rope_curve_object("Rigging_Running_Ratlines", thin_running, 0.017, col, ship_root, mat_rope)


# ==============================================================================
# 9. ANIMATED FLAGS & MASTHEAD PENNANT
# ==============================================================================
def build_flags(cols: dict, mats: dict, ship_root, hull_info: dict, rig_info: dict) -> None:
    log_step("Flags", "Creating animated Red Ensign & mainmast commissioning pennant")
    col = cols["COL_Ship_Flags"]

    # Wind flows roughly toward (-X * 0.45, +Y * 0.90) relative to ship,
    # and apparent wind streams aft/port along (-0.32, -0.94, 0.05) for stern ensign & pennant
    fly_dir = Vector((-0.34, -0.93, 0.08)).normalized()

    # ------------------------------------------------------------------
    # A. Stern Red Ensign (кормовой красный флаг с кантоном)
    # ------------------------------------------------------------------
    top = hull_info["flagstaff_top"]
    base = hull_info["flagstaff_base"]
    staff_dir = (top - base).normalized()

    hoist_h = 2.65
    fly_l = 4.60
    p_hoist_top = top - staff_dir * 0.15
    p_hoist_bot = p_hoist_top - staff_dir * hoist_h

    nx, ny = 36, 20
    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.new("UVMap")
    grid = []
    weights = []
    for j in range(ny):
        v = j / (ny - 1)  # 0 bottom, 1 top
        row = []
        for i in range(nx):
            u = i / (nx - 1)  # 0 hoist, 1 fly
            p_edge = p_hoist_bot.lerp(p_hoist_top, v)
            # Gentle gravity droop along fly
            droop = Vector((0.0, 0.0, -0.35 * (u ** 1.7)))
            p = p_edge + fly_dir * (fly_l * u) + droop
            row.append(bm.verts.new(p))
            weights.append(min(1.0, u ** 1.15))
        grid.append(row)

    for j in range(ny - 1):
        for i in range(nx - 1):
            f = bm.faces.new((grid[j][i], grid[j][i + 1], grid[j + 1][i + 1], grid[j + 1][i]))
            f.material_index = 0
            u0, u1 = i / (nx - 1), (i + 1) / (nx - 1)
            v0, v1 = j / (ny - 1), (j + 1) / (ny - 1)
            f.loops[0][uv_layer].uv = (u0, v0)
            f.loops[1][uv_layer].uv = (u1, v0)
            f.loops[2][uv_layer].uv = (u1, v1)
            f.loops[3][uv_layer].uv = (u0, v1)

    ensign_obj = create_mesh_object("Ship_Red_Ensign", bm, col, ship_root, mats["Mat_Ensign_Flag"], smooth=True)
    vg = ensign_obj.vertex_groups.new(name="Flag_Wave")
    for idx, w in enumerate(weights):
        vg.add([idx], w, 'REPLACE')

    # Dual layered WAVE modifiers for crisp fluttering in wind
    w1 = ensign_obj.modifiers.new("Flag_Wave_Primary", type='WAVE')
    w1.use_x = True
    w1.use_y = True
    w1.use_normal = True
    w1.vertex_group = "Flag_Wave"
    w1.height = 0.42 * CONFIG["WIND_STRENGTH"]
    w1.width = 1.65
    w1.speed = 0.34 * CONFIG["WIND_STRENGTH"]
    w1.start_position_x = p_hoist_top.x
    w1.start_position_y = p_hoist_top.y

    w2 = ensign_obj.modifiers.new("Flag_Wave_Flutter", type='WAVE')
    w2.use_x = True
    w2.use_y = True
    w2.use_normal = True
    w2.vertex_group = "Flag_Wave"
    w2.height = 0.16 * CONFIG["WIND_STRENGTH"]
    w2.width = 0.72
    w2.speed = 0.68 * CONFIG["WIND_STRENGTH"]
    w2.time_offset = 17.0
    w2.start_position_x = p_hoist_top.x
    w2.start_position_y = p_hoist_top.y

    # ------------------------------------------------------------------
    # B. Long Narrow Crimson Pennant at Mainmast Truck (вымпел)
    # ------------------------------------------------------------------
    p_truck = rig_info["masts"]["Main"]["truck"] + Vector((0, 0, 0.12))
    pen_l = 6.8
    pen_h0 = 0.36
    nx_p, ny_p = 32, 6
    bm_p = bmesh.new()
    grid_p = []
    w_p = []
    for j in range(ny_p):
        v = j / (ny_p - 1) - 0.5  # -0.5..+0.5
        row = []
        for i in range(nx_p):
            u = i / (nx_p - 1)
            half_h = pen_h0 * (1.0 - 0.90 * u) * 0.5
            p = p_truck + fly_dir * (pen_l * u) + Vector((0, 0, v * 2.0 * half_h - 0.25 * u * u))
            row.append(bm_p.verts.new(p))
            w_p.append(min(1.0, u ** 1.1))
        grid_p.append(row)
    for j in range(ny_p - 1):
        for i in range(nx_p - 1):
            bm_p.faces.new((grid_p[j][i], grid_p[j][i + 1], grid_p[j + 1][i + 1], grid_p[j + 1][i]))

    pen_obj = create_mesh_object("Ship_Mainmast_Pennant", bm_p, col, ship_root, mats["Mat_Pennant_Red"], smooth=True)
    vg_p = pen_obj.vertex_groups.new(name="Pennant_Wave")
    for idx, w in enumerate(w_p):
        vg_p.add([idx], w, 'REPLACE')
    wp = pen_obj.modifiers.new("Pennant_Wave_Mod", type='WAVE')
    wp.use_normal = True
    wp.vertex_group = "Pennant_Wave"
    wp.height = 0.38 * CONFIG["WIND_STRENGTH"]
    wp.width = 1.45
    wp.speed = 0.45 * CONFIG["WIND_STRENGTH"]


# ==============================================================================
# 10. OCEAN, SEAMLESS HORIZON RING & KELVIN WAKE / BOW WAVE
# ==============================================================================
def build_ocean_and_wake(cols: dict, mats: dict, ship_root) -> dict:
    log_step("Ocean & Wake", "Generating Ocean modifier mesh, horizon extension & foaming V-wake")
    col = cols["COL_Ocean"]

    # ------------------------------------------------------------------
    # A. Main Animated Ocean Mesh (centered at origin!)
    # ------------------------------------------------------------------
    spatial_size = 64
    repeats = max(3, int(round(CONFIG["OCEAN_SIZE"] / spatial_size)))
    if repeats % 2 == 0:
        repeats += 1  # Odd repeat count centers cleanly

    bm_oc = bmesh.new()
    bmesh.ops.create_grid(bm_oc, x_segments=1, y_segments=1, size=1.0)
    ocean_obj = create_mesh_object("Ocean_Mesh", bm_oc, col, None, mats["Mat_Ocean"], smooth=True)

    # IMPORTANT: Blender's OCEAN modifier repeats in +X and +Y from [-spatial/2 .. spatial*(rep-0.5)]
    offset = -spatial_size * (repeats - 1) * 0.5
    ocean_obj.location = (offset, offset, 0.0)

    oc_mod = ocean_obj.modifiers.new(name="Ocean", type='OCEAN')
    oc_mod.geometry_mode = 'GENERATE'
    oc_mod.spatial_size = spatial_size
    oc_mod.repeat_x = repeats
    oc_mod.repeat_y = repeats
    oc_mod.viewport_resolution = CONFIG["OCEAN_VIEWPORT_RES"]
    oc_mod.resolution = CONFIG["OCEAN_RENDER_RES"]
    oc_mod.depth = 180.0
    oc_mod.choppiness = 1.55
    oc_mod.wave_scale = 1.95 * CONFIG["WIND_STRENGTH"]
    oc_mod.wave_scale_min = 0.08
    oc_mod.wind_velocity = 10.8 * CONFIG["WIND_STRENGTH"]
    oc_mod.wave_alignment = 0.35
    oc_mod.wave_direction = math.radians(25.0)
    oc_mod.damping = 0.45
    oc_mod.use_foam = True
    oc_mod.foam_layer_name = "foam"
    oc_mod.foam_coverage = 0.16

    # Smooth ocean wave time evolution + forward ship travel illusion
    oc_mod.time = 1.0
    oc_mod.keyframe_insert(data_path="time", frame=1)
    oc_mod.time = 1.0 + (CONFIG["TOTAL_FRAMES"] / CONFIG["FPS"]) * 1.15
    oc_mod.keyframe_insert(data_path="time", frame=CONFIG["TOTAL_FRAMES"])

    # Also animate Ocean ripple mapping slightly along -Y for forward speed sense
    nt_oc = mats["Mat_Ocean"].node_tree
    mp_rip = nt_oc.nodes.get("Ocean_Ripple_Mapping")
    if mp_rip:
        mp_rip.inputs["Location"].default_value = (0.0, 0.0, 0.0)
        mp_rip.inputs["Location"].keyframe_insert("default_value", frame=1)
        mp_rip.inputs["Location"].default_value = (0.0, 42.0, 0.0)
        mp_rip.inputs["Location"].keyframe_insert("default_value", frame=CONFIG["TOTAL_FRAMES"])

    # ------------------------------------------------------------------
    # B. Seamless Outer Horizon Ring (extends water out to 1600 m)
    # ------------------------------------------------------------------
    half_oc = spatial_size * repeats * 0.5
    inner_r = half_oc - 4.0
    outer_r = 1600.0
    bm_ring = bmesh.new()
    n_seg = 64
    inner_v = []
    outer_v = []
    for i in range(n_seg):
        a = 2.0 * math.pi * i / n_seg
        ca, sa = math.cos(a), math.sin(a)
        inner_v.append(bm_ring.verts.new(Vector((ca * inner_r, sa * inner_r, -0.18))))
        outer_v.append(bm_ring.verts.new(Vector((ca * outer_r, sa * outer_r, -0.25))))
    for i in range(n_seg):
        ni = (i + 1) % n_seg
        bm_ring.faces.new((inner_v[i], outer_v[i], outer_v[ni], inner_v[ni]))
    create_mesh_object("Ocean_Horizon_Ring", bm_ring, col, None, mats["Mat_Ocean"], smooth=True)

    # ------------------------------------------------------------------
    # C. Sculpted Kelvin V-Wake & Bow Wave Sheet riding the surface
    # ------------------------------------------------------------------
    bm_wk = bmesh.new()
    uv_wk = bm_wk.loops.layers.uv.new("UVMap")
    nx_w, ny_w = 34, 48
    y_aft, y_bow = -82.0, 17.5
    grid_w = []
    for j in range(ny_w):
        v = j / (ny_w - 1)  # 0 far aft -> 1 bow tip
        y = y_aft + (y_bow - y_aft) * v
        # Width widens smoothly behind the ship in a classic Kelvin V
        half_w = 5.2 + (1.0 - v) * 26.0
        row = []
        for i in range(nx_w):
            u = i / (nx_w - 1)
            x = (-1.0 + 2.0 * u) * half_w
            # Slight bow wave crest near stem
            bow_crest = 0.42 * math.exp(-((y - 13.5) ** 2) / 14.0) * math.exp(-(x ** 2) / 18.0)
            row.append(bm_wk.verts.new(Vector((x, y, 0.14 + bow_crest))))
        grid_w.append(row)
    for j in range(ny_w - 1):
        for i in range(nx_w - 1):
            f = bm_wk.faces.new((grid_w[j][i], grid_w[j][i + 1], grid_w[j + 1][i + 1], grid_w[j + 1][i]))
            u0, u1 = i / (nx_w - 1), (i + 1) / (nx_w - 1)
            v0, v1 = j / (ny_w - 1), (j + 1) / (ny_w - 1)
            f.loops[0][uv_wk].uv = (u0, v0)
            f.loops[1][uv_wk].uv = (u1, v0)
            f.loops[2][uv_wk].uv = (u1, v1)
            f.loops[3][uv_wk].uv = (u0, v1)

    wake_obj = create_mesh_object("Ship_Wake_Foam", bm_wk, col, None, mats["Mat_Wake_Foam"], smooth=True)
    # Follow ship horizontal X/Y position without pitching/rolling deep underwater
    c_loc = wake_obj.constraints.new('COPY_LOCATION')
    c_loc.target = ship_root
    c_loc.use_x = True
    c_loc.use_y = True
    c_loc.use_z = False

    # Project wake gently onto ocean waves so foam hugs crests & troughs
    sw = wake_obj.modifiers.new("Wake_Hug_Ocean", type='SHRINKWRAP')
    sw.wrap_method = 'PROJECT'
    sw.use_project_z = True
    sw.use_positive_direction = True
    sw.use_negative_direction = True
    sw.target = ocean_obj
    sw.offset = 0.08

    # Animate wake foam scrolling aft along UV.y
    nt_wk = mats["Mat_Wake_Foam"].node_tree
    mp_wk = nt_wk.nodes.get("Wake_Scroll_Mapping")
    if mp_wk:
        mp_wk.inputs["Location"].default_value = (0.0, 0.0, 0.0)
        mp_wk.inputs["Location"].keyframe_insert("default_value", frame=1)
        mp_wk.inputs["Location"].default_value = (0.0, 14.0, 0.0)
        mp_wk.inputs["Location"].keyframe_insert("default_value", frame=CONFIG["TOTAL_FRAMES"])

    # Make linear interpolation for ocean & wake texture scrolling
    for item in (ocean_obj, mats["Mat_Ocean"].node_tree, mats["Mat_Wake_Foam"].node_tree):
        if item.animation_data and item.animation_data.action:
            for fc in item.animation_data.action.fcurves:
                for kp in fc.keyframe_points:
                    kp.interpolation = 'LINEAR'

    return {"ocean": ocean_obj, "wake": wake_obj}


# ==============================================================================
# 11. WEATHER PRESETS (STORM & SUNNY), PROCEDURAL WORLD SKY & LIGHTING
# ==============================================================================
def build_environment_and_lighting(cols: dict, mats: dict) -> dict:
    log_step("Environment", "Setting up STORM & SUNNY procedural sky shaders, lighting & weather transition")
    col = cols["COL_Environment"]
    scene = bpy.context.scene

    # ------------------------------------------------------------------
    # A. Procedural Dual-Weather World Shader
    # ------------------------------------------------------------------
    world = bpy.data.worlds.new("World_Ocean_Sky")
    scene.world = world
    world.use_nodes = True
    nt = world.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputWorld")
    out.location = (900, 0)
    bg = nt.nodes.new("ShaderNodeBackground")
    bg.location = (650, 0)
    nt.links.new(bg.outputs["Background"], out.inputs["Surface"])

    w_val = nt.nodes.new("ShaderNodeValue")
    w_val.name = "Weather_Factor"
    w_val.label = "Weather_Factor (0=STORM, 1=SUNNY)"
    init_wf = 0.0 if CONFIG["WEATHER_PRESET"] == "STORM" else 1.0
    w_val.outputs["Value"].default_value = init_wf

    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["Generated"], sep.inputs["Vector"])

    # Horizon elevation ramp [0..1]
    elev = nt.nodes.new("ShaderNodeMapRange")
    elev.clamp = True
    elev.inputs["From Min"].default_value = 0.01
    elev.inputs["From Max"].default_value = 0.28
    nt.links.new(sep.outputs["Z"], elev.inputs["Value"])

    # Perspective cloud-plane coordinates: (X / (|Z|+0.14), Y / (|Z|+0.14), 0)
    z_abs = nt.nodes.new("ShaderNodeMath")
    z_abs.operation = 'ABSOLUTE'
    nt.links.new(sep.outputs["Z"], z_abs.inputs[0])
    z_pad = nt.nodes.new("ShaderNodeMath")
    z_pad.operation = 'ADD'
    z_pad.inputs[1].default_value = 0.14
    nt.links.new(z_abs.outputs["Value"], z_pad.inputs[0])

    cx_div = nt.nodes.new("ShaderNodeMath")
    cx_div.operation = 'DIVIDE'
    nt.links.new(sep.outputs["X"], cx_div.inputs[0])
    nt.links.new(z_pad.outputs["Value"], cx_div.inputs[1])

    cy_div = nt.nodes.new("ShaderNodeMath")
    cy_div.operation = 'DIVIDE'
    nt.links.new(sep.outputs["Y"], cy_div.inputs[0])
    nt.links.new(z_pad.outputs["Value"], cy_div.inputs[1])

    cloud_vec = nt.nodes.new("ShaderNodeCombineXYZ")
    nt.links.new(cx_div.outputs["Value"], cloud_vec.inputs["X"])
    nt.links.new(cy_div.outputs["Value"], cloud_vec.inputs["Y"])

    # ---- STORM SKY: Perspective brooding clouds with bright silver-grey breaks ----
    n_st1 = nt.nodes.new("ShaderNodeTexNoise")
    n_st1.inputs["Scale"].default_value = 0.42
    n_st1.inputs["Detail"].default_value = 6.5
    n_st1.inputs["Roughness"].default_value = 0.62
    n_st1.inputs["Distortion"].default_value = 0.75
    nt.links.new(cloud_vec.outputs["Vector"], n_st1.inputs["Vector"])

    n_st2 = nt.nodes.new("ShaderNodeTexNoise")
    n_st2.inputs["Scale"].default_value = 1.45
    n_st2.inputs["Detail"].default_value = 5.0
    n_st2.inputs["Distortion"].default_value = 0.45
    nt.links.new(cloud_vec.outputs["Vector"], n_st2.inputs["Vector"])

    mix_st_n = nt.nodes.new("ShaderNodeMix")
    mix_st_n.data_type = 'FLOAT'
    mix_st_n.inputs["Factor"].default_value = 0.35
    nt.links.new(n_st1.outputs["Fac"], mix_st_n.inputs["A"])
    nt.links.new(n_st2.outputs["Fac"], mix_st_n.inputs["B"])

    st_cloud_ramp = nt.nodes.new("ShaderNodeValToRGB")
    st_cloud_ramp.color_ramp.elements[0].position = 0.32
    st_cloud_ramp.color_ramp.elements[0].color = (0.038, 0.058, 0.085, 1.0)  # Deep brooding storm base
    e_mid = st_cloud_ramp.color_ramp.elements.new(0.56)
    e_mid.color = (0.135, 0.175, 0.225, 1.0)                                 # Steel-blue overcast
    st_cloud_ramp.color_ramp.elements[2].position = 0.76
    st_cloud_ramp.color_ramp.elements[2].color = (0.58, 0.63, 0.69, 1.0)     # Luminous silver cloud break
    nt.links.new(mix_st_n.outputs["Result"], st_cloud_ramp.inputs["Fac"])

    # Soft horizon haze blend only right along horizon band
    st_horiz = nt.nodes.new("ShaderNodeMix")
    st_horiz.data_type = 'RGBA'
    st_horiz.inputs["A"].default_value = (0.14, 0.18, 0.23, 1.0)
    nt.links.new(elev.outputs["Result"], st_horiz.inputs["Factor"])
    nt.links.new(st_cloud_ramp.outputs["Color"], st_horiz.inputs["B"])

    # ---- SUNNY SKY: Clear cobalt-to-pale-azure gradient + wispy cirrus clouds ----
    sun_grad = nt.nodes.new("ShaderNodeValToRGB")
    sun_grad.color_ramp.elements[0].position = 0.0
    sun_grad.color_ramp.elements[0].color = (0.45, 0.72, 0.95, 1.0)  # Pale horizon azure
    e_s = sun_grad.color_ramp.elements.new(0.40)
    e_s.color = (0.10, 0.38, 0.80, 1.0)
    sun_grad.color_ramp.elements[2].position = 0.95
    sun_grad.color_ramp.elements[2].color = (0.03, 0.14, 0.48, 1.0)  # Deep zenith cobalt
    nt.links.new(elev.outputs["Result"], sun_grad.inputs["Fac"])

    n_cir = nt.nodes.new("ShaderNodeTexNoise")
    n_cir.inputs["Scale"].default_value = 0.55
    n_cir.inputs["Detail"].default_value = 6.0
    n_cir.inputs["Distortion"].default_value = 0.9
    nt.links.new(cloud_vec.outputs["Vector"], n_cir.inputs["Vector"])

    cir_ramp = nt.nodes.new("ShaderNodeValToRGB")
    cir_ramp.color_ramp.elements[0].position = 0.56
    cir_ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    cir_ramp.color_ramp.elements[1].position = 0.80
    cir_ramp.color_ramp.elements[1].color = (0.48, 0.48, 0.48, 1.0)
    nt.links.new(n_cir.outputs["Fac"], cir_ramp.inputs["Fac"])

    sun_sky = nt.nodes.new("ShaderNodeMix")
    sun_sky.data_type = 'RGBA'
    sun_sky.inputs["B"].default_value = (0.96, 0.98, 1.0, 1.0)
    nt.links.new(cir_ramp.outputs["Color"], sun_sky.inputs["Factor"])
    nt.links.new(sun_grad.outputs["Color"], sun_sky.inputs["A"])

    # ---- BLEND STORM <-> SUNNY SKY ----
    sky_mix = nt.nodes.new("ShaderNodeMix")
    sky_mix.data_type = 'RGBA'
    nt.links.new(w_val.outputs["Value"], sky_mix.inputs["Factor"])
    nt.links.new(st_horiz.outputs["Result"], sky_mix.inputs["A"])
    nt.links.new(sun_sky.outputs["Result"], sky_mix.inputs["B"])
    nt.links.new(sky_mix.outputs["Result"], bg.inputs["Color"])

    # Background strength: 1.25 in STORM -> 1.85 in SUNNY
    str_map = nt.nodes.new("ShaderNodeMapRange")
    str_map.inputs["To Min"].default_value = 1.25
    str_map.inputs["To Max"].default_value = 1.85
    nt.links.new(w_val.outputs["Value"], str_map.inputs["Value"])
    nt.links.new(str_map.outputs["Result"], bg.inputs["Strength"])

    # ------------------------------------------------------------------
    # B. Key Sun Light (shifts between muted cloud-break rim & bright warm sun)
    # ------------------------------------------------------------------
    sun_data = bpy.data.lights.new(name="Sun_Key", type='SUN')
    sun_obj = bpy.data.objects.new(name="Sun_Key", object_data=sun_data)
    link_obj(sun_obj, col)

    # Subtle cool storm fill/rim light for wet hull sheen & sail silhouette
    rim_data = bpy.data.lights.new(name="Storm_Rim_Light", type='SUN')
    rim_data.energy = 0.75
    rim_data.color = (0.72, 0.83, 0.96)
    rim_data.angle = math.radians(16.0)
    rim_obj = bpy.data.objects.new(name="Storm_Rim_Light", object_data=rim_data)
    rim_obj.rotation_euler = Euler((math.radians(66.0), 0.0, math.radians(-140.0)), 'XYZ')
    link_obj(rim_obj, col)

    # Helper to apply or keyframe weather state (wf: 0.0=STORM, 1.0=SUNNY)
    ocean_w_val = mats["Mat_Ocean"].node_tree.nodes.get("Weather_Factor")

    def apply_weather_state(wf: float, frame: int = None):
        # Lerp parameters between STORM (0.0) and SUNNY (1.0)
        sun_data.energy = 1.85 * (1.0 - wf) + 5.8 * wf
        sun_data.color = (
            0.85 * (1.0 - wf) + 1.00 * wf,
            0.90 * (1.0 - wf) + 0.95 * wf,
            0.97 * (1.0 - wf) + 0.86 * wf,
        )
        sun_data.angle = math.radians(9.0 * (1.0 - wf) + 0.9 * wf)
        # In storm: dramatic low cloud-break rim; in sunny: crisp higher daylight angle
        rot_x = math.radians(64.0 * (1.0 - wf) + 38.0 * wf)
        rot_z = math.radians(135.0 * (1.0 - wf) + 58.0 * wf)
        sun_obj.rotation_euler = Euler((rot_x, 0.0, rot_z), 'XYZ')
        rim_data.energy = 0.85 * (1.0 - wf) + 0.15 * wf

        w_val.outputs["Value"].default_value = wf
        if ocean_w_val:
            ocean_w_val.outputs["Value"].default_value = wf

        if frame is not None:
            sun_data.keyframe_insert("energy", frame=frame)
            sun_data.keyframe_insert("color", frame=frame)
            sun_data.keyframe_insert("angle", frame=frame)
            sun_obj.keyframe_insert("rotation_euler", frame=frame)
            rim_data.keyframe_insert("energy", frame=frame)
            w_val.outputs["Value"].keyframe_insert("default_value", frame=frame)
            if ocean_w_val:
                ocean_w_val.outputs["Value"].keyframe_insert("default_value", frame=frame)

    if CONFIG["ANIMATE_WEATHER_SWITCH"]:
        tf = CONFIG["TOTAL_FRAMES"]
        # 0-27%: STORM | 27-36%: -> SUNNY | 36-62%: SUNNY | 62-72%: -> STORM | 72-100%: STORM
        keyframes = [
            (1, 0.0),
            (int(tf * 0.27), 0.0),
            (int(tf * 0.36), 1.0),
            (int(tf * 0.62), 1.0),
            (int(tf * 0.72), 0.0),
            (tf, 0.0),
        ]
        for fr, wf in keyframes:
            apply_weather_state(wf, frame=fr)
    else:
        apply_weather_state(init_wf, frame=None)

    return {"world": world, "sun": sun_obj, "rim": rim_obj}


# ==============================================================================
# 12. SHIP MOTION (HEAVE, PITCH, ROLL) & CINEMATIC CAMERA ORBIT
# ==============================================================================
def animate_ship_and_camera(cols: dict, ship_root) -> dict:
    log_step("Animation & Camera", "Animating frigate heave/pitch/roll & 4-act cinematic camera orbit")
    col = cols["COL_Cameras"]
    tf = CONFIG["TOTAL_FRAMES"]
    fps = CONFIG["FPS"]

    # ------------------------------------------------------------------
    # A. Ship_Root Harmonic Heave, Pitch (X) & Roll (Y) with phase shift
    # ------------------------------------------------------------------
    step = 6
    for fr in range(1, tf + 1, step):
        t = (fr - 1) / float(fps)
        heave = 0.44 * math.sin(t * 1.15) + 0.12 * math.sin(t * 2.35 + 0.7)
        pitch = math.radians(2.15 * math.sin(t * 1.15 + 0.55) + 0.45 * math.sin(t * 2.1))
        roll = math.radians(4.35 * math.sin(t * 0.82 + 1.35) + 0.65 * math.sin(t * 1.75))
        yaw = math.radians(0.85 * math.sin(t * 0.42))

        ship_root.location = (0.0, 0.0, heave)
        ship_root.rotation_euler = Euler((pitch, roll, yaw), 'XYZ')
        ship_root.keyframe_insert("location", frame=fr)
        ship_root.keyframe_insert("rotation_euler", frame=fr)

    # Ensure final frame is keyframed
    if tf % step != 1:
        t = (tf - 1) / float(fps)
        ship_root.location = (0.0, 0.0, 0.44 * math.sin(t * 1.15))
        ship_root.rotation_euler = Euler((
            math.radians(2.15 * math.sin(t * 1.15 + 0.55)),
            math.radians(4.35 * math.sin(t * 0.82 + 1.35)),
            math.radians(0.85 * math.sin(t * 0.42)),
        ), 'XYZ')
        ship_root.keyframe_insert("location", frame=tf)
        ship_root.keyframe_insert("rotation_euler", frame=tf)

    # ------------------------------------------------------------------
    # B. Camera Target Empty (parented to Ship_Root at Z ~10.8 m for full-rig framing)
    # ------------------------------------------------------------------
    cam_target = bpy.data.objects.new("Cam_Target", None)
    cam_target.empty_display_type = 'PLAIN_AXES'
    cam_target.empty_display_size = 1.5
    link_obj(cam_target, col, ship_root)

    # Balanced vertical target so entire ship from waterline to mainmast pennant fits cleanly
    target_keys = [
        (1, (0.0, 0.5, 11.2)),
        (int(tf * 0.25), (0.0, 1.0, 11.0)),
        (int(tf * 0.45), (0.0, -1.0, 7.5)),   # High aerial view centers hull + wake
        (int(tf * 0.62), (0.0, 8.2, 8.2)),    # Focus on bow, bowsprit & backlit jibs
        (int(tf * 0.74), (0.0, 4.0, 9.8)),
        (int(tf * 0.88), (0.0, -1.5, 10.6)),  # Full stern gallery, sails & ensign
        (tf, (0.0, -0.5, 11.0)),
    ]
    for fr, loc in target_keys:
        cam_target.location = loc
        cam_target.keyframe_insert("location", frame=fr)

    # ------------------------------------------------------------------
    # C. Main Cinematic Camera with TRACK_TO & 4-Act Orbital Path
    # ------------------------------------------------------------------
    cam_data = bpy.data.cameras.new("Main_Camera")
    cam_data.lens = 36.0
    cam_data.sensor_width = 36.0
    cam_data.clip_start = 0.2
    cam_data.clip_end = 3500.0
    cam_obj = bpy.data.objects.new("Main_Camera", cam_data)
    link_obj(cam_obj, col)
    bpy.context.scene.camera = cam_obj

    track = cam_obj.constraints.new('TRACK_TO')
    track.target = cam_target
    track.track_axis = 'TRACK_NEGATIVE_Z'
    track.up_axis = 'UP_Y'

    # 4-Act orbital trajectory framing full ship silhouette from waves to pennant:
    # 0-25%  : Low broadside profile above stormy waves
    # 25-50% : Crane up to elevated 3/4 view (during SUNNY transition)
    # 50-75% : Dramatic low swoop close to bowsprit, figurehead & backlit jibs
    # 75-100%: Wide sweeping stern pull-back returning to storm
    cam_keys = [
        (1, (58.0, -11.0, 6.2)),
        (int(tf * 0.14), (55.0, 8.0, 7.8)),
        (int(tf * 0.25), (48.0, 26.0, 14.5)),
        (int(tf * 0.38), (40.0, 38.0, 29.0)),
        (int(tf * 0.50), (24.0, 46.0, 32.0)),
        (int(tf * 0.62), (-25.0, 29.0, 5.4)),
        (int(tf * 0.74), (-42.0, 8.0, 8.2)),
        (int(tf * 0.87), (-46.0, -34.0, 12.0)),
        (tf, (26.0, -56.0, 14.0)),
    ]
    for fr, loc in cam_keys:
        cam_obj.location = loc
        cam_obj.keyframe_insert("location", frame=fr)

    # Smooth Bezier easing for cinematic camera & ship motion
    for obj in (ship_root, cam_target, cam_obj):
        if obj.animation_data and obj.animation_data.action:
            for fc in obj.animation_data.action.fcurves:
                for kp in fc.keyframe_points:
                    kp.interpolation = 'BEZIER'
                    kp.handle_left_type = 'AUTO_CLAMPED'
                    kp.handle_right_type = 'AUTO_CLAMPED'

    return {"camera": cam_obj, "target": cam_target}


# ==============================================================================
# 13. RENDER SETTINGS, COLOR MANAGEMENT (AgX) & COMPOSITOR (MIST + GLARE)
# ==============================================================================
def configure_render_and_compositor() -> None:
    log_step("Render & Compositor", "Configuring Cycles/EEVEE, AgX color management, Mist & Glare")
    scene = bpy.context.scene
    scene.frame_start = 1
    scene.frame_end = CONFIG["TOTAL_FRAMES"]
    scene.frame_current = 1
    scene.render.fps = CONFIG["FPS"]
    scene.render.resolution_x = CONFIG["RENDER_RES_X"]
    scene.render.resolution_y = CONFIG["RENDER_RES_Y"]
    scene.render.resolution_percentage = 100

    # Safe Render Engine selection (supports Blender 4.0 EEVEE & 4.2+ EEVEE_NEXT)
    req_engine = CONFIG["RENDER_ENGINE"]
    if req_engine == "CYCLES":
        scene.render.engine = 'CYCLES'
        scene.cycles.device = 'CPU'
        scene.cycles.samples = CONFIG["CYCLES_SAMPLES"]
        scene.cycles.use_adaptive_sampling = True
        scene.cycles.max_bounces = 8
        scene.cycles.diffuse_bounces = 3
        scene.cycles.glossy_bounces = 4
        scene.cycles.transmission_bounces = 4
        scene.cycles.transparent_max_bounces = 8
        if CONFIG["USE_CPU_DENOISE"]:
            avail_denoisers = []
            if "denoiser" in scene.cycles.bl_rna.properties:
                avail_denoisers = [i.identifier for i in scene.cycles.bl_rna.properties["denoiser"].enum_items]
            if "OPENIMAGEDENOISE" in avail_denoisers:
                scene.cycles.use_denoising = True
                scene.cycles.denoiser = 'OPENIMAGEDENOISE'
            else:
                scene.cycles.use_denoising = False
                log_step("Render", "OpenImageDenoise not built into this Blender binary — skipping denoiser")
    else:
        for eng in (req_engine, "BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
            try:
                scene.render.engine = eng
                break
            except Exception:
                continue

    # Color Management: AgX - Medium High Contrast with safe Filmic fallback
    vs = scene.view_settings
    for vt_name, look_name in (
        ("AgX", "AgX - Medium High Contrast"),
        ("Filmic", "Medium High Contrast"),
        ("Standard", "None"),
    ):
        try:
            vs.view_transform = vt_name
            try:
                vs.look = look_name
            except Exception:
                vs.look = "None"
            break
        except Exception:
            continue
    vs.exposure = 0.0
    vs.gamma = 1.0

    # Enable Mist Pass for clean atmospheric horizon haze (zero fireflies!)
    view_layer = scene.view_layers[0]
    view_layer.use_pass_mist = True
    scene.world.mist_settings.start = 85.0
    scene.world.mist_settings.depth = 720.0
    scene.world.mist_settings.falloff = 'QUADRATIC'

    # Compositor: Weather-matched Mist horizon fade + Fog Glow Glare + subtle vignette
    scene.use_nodes = True
    ct = scene.node_tree
    ct.nodes.clear()

    rl = ct.nodes.new("CompositorNodeRLayers")
    rl.location = (-500, 0)

    mist_mul = ct.nodes.new("CompositorNodeMath")
    mist_mul.operation = 'MULTIPLY'
    mist_mul.inputs[1].default_value = 0.48
    mist_mul.location = (-250, -180)
    if "Mist" in rl.outputs:
        ct.links.new(rl.outputs["Mist"], mist_mul.inputs[0])

    mist_mix = ct.nodes.new("CompositorNodeMixRGB")
    mist_mix.blend_type = 'MIX'
    storm_mist = (0.15, 0.19, 0.24, 1.0)
    sunny_mist = (0.50, 0.72, 0.92, 1.0)
    mist_mix.inputs[2].default_value = storm_mist if CONFIG["WEATHER_PRESET"] == "STORM" else sunny_mist
    mist_mix.location = (-40, 0)
    ct.links.new(mist_mul.outputs["Value"], mist_mix.inputs["Fac"])
    ct.links.new(rl.outputs["Image"], mist_mix.inputs[1])

    if CONFIG["ANIMATE_WEATHER_SWITCH"]:
        tf = CONFIG["TOTAL_FRAMES"]
        for fr, col_m in (
            (1, storm_mist),
            (int(tf * 0.27), storm_mist),
            (int(tf * 0.36), sunny_mist),
            (int(tf * 0.62), sunny_mist),
            (int(tf * 0.72), storm_mist),
            (tf, storm_mist),
        ):
            mist_mix.inputs[2].default_value = col_m
            mist_mix.inputs[2].keyframe_insert("default_value", frame=fr)

    # Subtle Fog Glow Glare for water speculars & cabin lanterns
    glare = ct.nodes.new("CompositorNodeGlare")
    glare.glare_type = 'FOG_GLOW'
    glare.quality = 'HIGH'
    glare.threshold = 1.15
    glare.mix = -0.86  # Subtle ~0.14 glow contribution
    glare.size = 7
    glare.location = (180, 0)
    ct.links.new(mist_mix.outputs["Image"], glare.inputs["Image"])

    # Gentle cinematic vignette
    ellipse = ct.nodes.new("CompositorNodeEllipseMask")
    ellipse.width = 0.88
    ellipse.height = 0.85
    ellipse.location = (-40, -340)

    blur = ct.nodes.new("CompositorNodeBlur")
    blur.filter_type = 'FAST_GAUSS'
    blur.use_relative = True
    blur.factor_x = 28.0
    blur.factor_y = 28.0
    blur.location = (180, -340)
    ct.links.new(ellipse.outputs["Mask"], blur.inputs["Image"])

    vig_mix = ct.nodes.new("CompositorNodeMixRGB")
    vig_mix.blend_type = 'MULTIPLY'
    vig_mix.inputs["Fac"].default_value = 0.22
    vig_mix.location = (420, 0)
    ct.links.new(glare.outputs["Image"], vig_mix.inputs[1])
    ct.links.new(blur.outputs["Image"], vig_mix.inputs[2])

    comp_out = ct.nodes.new("CompositorNodeComposite")
    comp_out.location = (660, 0)
    ct.links.new(vig_mix.outputs["Image"], comp_out.inputs["Image"])


# ==============================================================================
# 14. MAIN ENTRY POINT
# ==============================================================================
def build_frigate_scene() -> None:
    log_step("Start", f"Building 18th-c Frigate Scene (Preset={CONFIG['WEATHER_PRESET']}, "
                      f"Switch={CONFIG['ANIMATE_WEATHER_SWITCH']}, Frames={CONFIG['TOTAL_FRAMES']})")

    clear_scene()
    cols = create_collections()
    mats = build_materials()

    # Master Ship Controller
    ship_root = bpy.data.objects.new("Ship_Root", None)
    ship_root.empty_display_type = 'ARROWS'
    ship_root.empty_display_size = 3.0
    ship_root.scale = (CONFIG["SHIP_SCALE"],) * 3
    link_obj(ship_root, cols["COL_Ship_Hull"])

    hull_info = build_hull_and_decks(cols, mats, ship_root)
    build_ordnance(cols, mats, ship_root)
    rig_info = build_masts_and_yards(cols, mats, ship_root)
    sail_clews = build_sails(cols, mats, ship_root, rig_info)
    build_rigging(cols, mats, ship_root, rig_info, sail_clews)
    build_flags(cols, mats, ship_root, hull_info, rig_info)

    build_ocean_and_wake(cols, mats, ship_root)
    build_environment_and_lighting(cols, mats)
    animate_ship_and_camera(cols, ship_root)
    configure_render_and_compositor()

    if CONFIG["SAVE_BLEND_PATH"]:
        bpy.ops.wm.save_as_mainfile(filepath=CONFIG["SAVE_BLEND_PATH"])
        log_step("Saved", CONFIG["SAVE_BLEND_PATH"])

    log_step("Done", "Scene constructed successfully! Ready to preview or render.")


if __name__ == "__main__":
    build_frigate_scene()
