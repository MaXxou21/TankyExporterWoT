"""Exécuté PAR Blender (jamais importé par l'application) :

    blender --background --factory-startup --python blender_bridge.py -- job.json

« build »   : crée la scène du char et l'enregistre en .blend / .fbx / .glb
« extract » : relit un .blend / .fbx / .glb et en sort la géométrie, les matériaux et les points d'ancrage
"""
import json
import os
import re
import sys
import traceback

import bpy
import numpy as np
from mathutils import Matrix, Vector

SUFFIX = re.compile(r"\.\d{3,}$")
ROOT_PREFIX = "WOT_"


def base_name(name):
    return SUFFIX.sub("", name)


def log(msg):
    print("[WOT]", msg, flush=True)


# ---------------------------------------------------------------- build
def make_material(mat, tex_dir, simple, group):
    m = bpy.data.materials.new(mat["name"])
    m["wot_identifier"] = mat["identifier"]
    m["wot_fx"] = mat["fx"]
    m["wot_props"] = json.dumps(mat["props"])
    if m.node_tree is None:  # toujours présent à partir de Blender 5
        m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (600, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (300, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    bsdf.inputs["Roughness"].default_value = 0.6
    images = {}
    for i, slot in enumerate(("diffuseMap", "normalMap", "metallicGlossMap", "excludeMaskAndAOMap")):
        fn = mat["images"].get(slot)
        if not fn:
            continue
        img = bpy.data.images.load(os.path.join(tex_dir, fn), check_existing=True)
        if slot != "diffuseMap":
            img.colorspace_settings.name = "Non-Color"
        img.alpha_mode = "CHANNEL_PACKED"
        node = nt.nodes.new("ShaderNodeTexImage")
        node.name = node.label = slot
        node.image = img
        node.location = (-700, 400 - 300 * i)
        images[slot] = node
    if "diffuseMap" in images:
        nt.links.new(images["diffuseMap"].outputs["Color"], bsdf.inputs["Base Color"])
        nt.nodes.active = images["diffuseMap"]
    if simple:
        return m
    if "normalMap" in images:
        g = nt.nodes.new("ShaderNodeGroup")
        g.node_tree = group
        g.location = (-350, 50)
        nt.links.new(images["normalMap"].outputs["Color"], g.inputs["ANM"])
        nt.links.new(images["normalMap"].outputs["Alpha"], g.inputs["ANM alpha"])
        nt.links.new(g.outputs["Normal"], bsdf.inputs["Normal"])
        if mat["alpha_test"]:
            nt.links.new(g.outputs["Alpha"], bsdf.inputs["Alpha"])
    if "metallicGlossMap" in images:
        sep = nt.nodes.new("ShaderNodeSeparateColor")
        sep.location = (-350, -250)
        inv = nt.nodes.new("ShaderNodeMath")
        inv.operation = "SUBTRACT"
        inv.inputs[0].default_value = 1.0
        inv.location = (-100, -250)
        nt.links.new(images["metallicGlossMap"].outputs["Color"], sep.inputs["Color"])
        nt.links.new(sep.outputs["Red"], inv.inputs[1])
        nt.links.new(inv.outputs["Value"], bsdf.inputs["Roughness"])
        nt.links.new(sep.outputs["Green"], bsdf.inputs["Metallic"])
    return m


def anm_group():
    """Décode la normale WoT (X dans l'alpha, Y dans le vert)."""
    ng = bpy.data.node_groups.new("WoT ANM", "ShaderNodeTree")
    itf = ng.interface
    itf.new_socket("ANM", in_out="INPUT", socket_type="NodeSocketColor")
    itf.new_socket("ANM alpha", in_out="INPUT", socket_type="NodeSocketFloat")
    itf.new_socket("Normal", in_out="OUTPUT", socket_type="NodeSocketVector")
    itf.new_socket("Alpha", in_out="OUTPUT", socket_type="NodeSocketFloat")
    n, links = ng.nodes, ng.links
    gi, go = n.new("NodeGroupInput"), n.new("NodeGroupOutput")
    sep = n.new("ShaderNodeSeparateColor")
    comb = n.new("ShaderNodeCombineColor")
    nm = n.new("ShaderNodeNormalMap")
    comb.inputs["Blue"].default_value = 1.0
    links.new(gi.outputs["ANM"], sep.inputs["Color"])
    links.new(gi.outputs["ANM alpha"], comb.inputs["Red"])
    links.new(sep.outputs["Green"], comb.inputs["Green"])
    links.new(comb.outputs["Color"], nm.inputs["Color"])
    links.new(nm.outputs["Normal"], go.inputs["Normal"])
    links.new(sep.outputs["Red"], go.inputs["Alpha"])
    for i, node in enumerate((gi, sep, comb, nm, go)):
        node.location = (i * 220, 0)
    return ng


def build_scene(job, simple):
    data = np.load(job["arrays"])
    tex_dir = job["textures"]
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene["wot_project"] = job["project_id"]
    group = None if simple else anm_group()
    mats = {k: make_material(v, tex_dir, simple, group) for k, v in job["materials"].items()}
    for part in job["parts"]:
        col = bpy.data.collections.new(part["part"])
        scene.collection.children.link(col)
        root = bpy.data.objects.new(ROOT_PREFIX + part["part"], None)
        root.empty_display_type = "PLAIN_AXES"
        root.empty_display_size = 0.5
        root["wot_part"] = part["part"]
        root.location = part["offset"]
        col.objects.link(root)
        rig = None
        if part["bones"]:
            arm = bpy.data.armatures.new(part["part"] + "_Rig")
            arm.display_type = "STICK"
            rig = bpy.data.objects.new(part["part"] + "_Rig", arm)
            rig.show_in_front = True
            col.objects.link(rig)
            rig.parent = root
            bpy.context.view_layer.objects.active = rig
            bpy.ops.object.mode_set(mode="EDIT")
            for b in part["bones"]:
                eb = arm.edit_bones.new(b["name"])
                eb.head = b["head"]
                eb.tail = Vector(b["head"]) + Vector((0, 0, 0.15))
            bpy.ops.object.mode_set(mode="OBJECT")
        for hp in part["locators"]:
            e = bpy.data.objects.new(hp["name"], None)
            e.empty_display_type = "ARROWS"
            e.empty_display_size = 0.15
            e["wot_node"] = hp["name"]
            col.objects.link(e)
            e.parent = root
            e.matrix_local = Matrix(hp["matrix"])
        for md in part["meshes"]:
            k = md["key"]
            pos, tris = data[k + "_pos"], data[k + "_tri"]
            # Une pièce ajoutée pivote et s'agrandit autour d'elle-même, pas autour du char.
            centre = (pos.min(0) + pos.max(0)) / 2 if md.get("piece") else np.zeros(3)
            pos = pos - centre
            me = bpy.data.meshes.new(md["name"])
            me.vertices.add(len(pos))
            me.vertices.foreach_set("co", pos.astype(np.float32).ravel())
            nt = len(tris)
            me.loops.add(nt * 3)
            me.loops.foreach_set("vertex_index", tris.astype(np.int32).ravel())
            me.polygons.add(nt)
            me.polygons.foreach_set("loop_start", np.arange(0, nt * 3, 3, dtype=np.int32))
            for name in md["materials"]:
                me.materials.append(mats[name])
            me.polygons.foreach_set("material_index", data[k + "_mat"].astype(np.int32))
            uv = me.uv_layers.new(name="UVMap")
            uv.data.foreach_set("uv", data[k + "_uv"].astype(np.float32).ravel())
            if k + "_uv2" in data:
                me.uv_layers.new(name="uv2").data.foreach_set("uv", data[k + "_uv2"].astype(np.float32).ravel())
            me.uv_layers.active_index = 0
            if k + "_col" in data:
                ca = me.color_attributes.new("wot_colour", "BYTE_COLOR", "CORNER")
                ca.data.foreach_set("color_srgb", data[k + "_col"].astype(np.float32).ravel())
            me.polygons.foreach_set("use_smooth", np.ones(nt, dtype=bool))
            me.update(calc_edges=True)
            me.normals_split_custom_set(data[k + "_nrm"].astype(np.float64).tolist())
            ob = bpy.data.objects.new(md["name"], me)
            ob["wot_skinned"] = bool(md["bones"])
            ob["wot_from"] = job["project_id"]
            if md.get("origin"):
                ob["wot_mesh"] = md["origin"]
            col.objects.link(ob)
            ob.parent = root
            ob.location = centre.tolist()
            if md["bones"]:
                groups = [ob.vertex_groups.new(name=b) for b in md["bones"]]
                bi, bw = data[k + "_bi"], data[k + "_bw"]
                for gi, g in enumerate(groups):
                    w = np.where(bi == gi, bw, 0).sum(1)
                    for val in np.unique(w[w > 0]):
                        g.add(np.nonzero(w == val)[0].tolist(), float(val), "REPLACE")
                mod = ob.modifiers.new("Rig", "ARMATURE")
                mod.object = rig
    bpy.context.view_layer.update()


def do_build(job):
    out = job["outputs"]
    if "blend" in out:
        build_scene(job, False)
        for screen in bpy.data.screens:
            for area in screen.areas:
                for sp in area.spaces:
                    if sp.type == "VIEW_3D":
                        sp.shading.type = "MATERIAL"
        bpy.context.preferences.filepaths.save_version = 0
        bpy.ops.wm.save_as_mainfile(filepath=out["blend"], relative_remap=True)
        log("blend ok")
    if "fbx" in out or "glb" in out:
        build_scene(job, True)
        if "fbx" in out:
            bpy.ops.export_scene.fbx(filepath=out["fbx"], use_custom_props=True, add_leaf_bones=False, bake_anim=False,
                                     path_mode="RELATIVE", mesh_smooth_type="OFF", colors_type="SRGB",
                                     object_types={"EMPTY", "ARMATURE", "MESH"}, use_armature_deform_only=False)
            log("fbx ok")
        if "glb" in out:
            bpy.ops.export_scene.gltf(filepath=out["glb"], export_format="GLB", export_extras=True, export_animations=False,
                                      export_skins=True, export_yup=True, export_def_bones=False)
            log("glb ok")
    return {}


# ---------------------------------------------------------------- extract
def open_file(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=path, load_ui=False, use_scripts=False)
        return
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path, use_custom_normals=True, use_custom_props=True, ignore_leaf_bones=False)
    elif ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    else:
        raise RuntimeError("Format non pris en charge : " + ext)


def find_root(ob):
    o = ob
    while o is not None:
        if o.type in {"EMPTY", "ARMATURE"} and base_name(o.name).startswith(ROOT_PREFIX):
            return o
        o = o.parent
    return None


def socket_image(sock, depth=0):
    """Remonte les liens jusqu'à une image. Retourne (image, canal)."""
    if sock is None or not sock.is_linked or depth > 8:
        return None, None
    link = sock.links[0]
    node = link.from_node
    if node.type == "TEX_IMAGE":
        return node.image, link.from_socket.name
    if node.type == "REROUTE":
        return socket_image(node.inputs[0], depth + 1)
    for s in node.inputs:
        img, ch = socket_image(s, depth + 1)
        if img is not None:
            if node.type in {"SEPARATE_COLOR", "SEPRGB"}:
                ch = link.from_socket.name
            return img, ch
    return None, None


class Images:
    def __init__(self, out_dir):
        self.out = out_dir
        self.done = {}

    def ref(self, img):
        if img is None or img.source not in {"FILE", "GENERATED"} or not all(img.size):
            return None
        if img.name in self.done:
            return self.done[img.name]
        path = bpy.path.abspath(img.filepath, library=img.library) if img.filepath else ""
        dirty = img.is_dirty or img.source == "GENERATED"
        info = {"name": base_name(os.path.splitext(img.name)[0]), "path": os.path.normpath(path) if path else "", "dirty": bool(dirty)}
        if dirty or img.packed_file or not os.path.isfile(path):
            target = os.path.join(self.out, "image_%d.png" % len(self.done))
            try:
                if img.packed_file and not dirty:
                    ext = os.path.splitext(img.filepath or img.name)[1].lower() or ".png"
                    target = os.path.splitext(target)[0] + ext
                    with open(target, "wb") as f:
                        f.write(img.packed_file.data)
                else:
                    cp = img.copy()
                    w, h = img.size
                    buf = np.empty(w * h * img.channels, np.float32)
                    img.pixels.foreach_get(buf)
                    cp.pixels.foreach_set(buf)
                    cp.file_format = "PNG"
                    cp.save(filepath=target)
                info["saved"] = target
            except Exception as exc:
                info["error"] = str(exc)
        self.done[img.name] = info
        return info


def read_material(m, images):
    d = {"name": m.name, "base": base_name(m.name)}
    for k in ("wot_identifier", "wot_fx", "wot_props"):
        if k in m.keys():
            d[k] = str(m[k])
    d["colour"] = list(m.diffuse_color)[:3]
    d["roughness"], d["metallic"] = float(m.roughness), float(m.metallic)
    slots, pbr = {}, {}
    if m.node_tree:
        for n in m.node_tree.nodes:
            if n.type == "TEX_IMAGE" and n.image and base_name(n.name) in ("diffuseMap", "normalMap", "metallicGlossMap", "excludeMaskAndAOMap"):
                slots[base_name(n.name)] = images.ref(n.image)
        bsdf = next((n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf:
            d["colour"] = list(bsdf.inputs["Base Color"].default_value)[:3]
            d["roughness"] = float(bsdf.inputs["Roughness"].default_value)
            d["metallic"] = float(bsdf.inputs["Metallic"].default_value)
            for key, sock in (("base", "Base Color"), ("normal", "Normal"), ("rough", "Roughness"), ("metal", "Metallic"), ("alpha", "Alpha")):
                img, ch = socket_image(bsdf.inputs[sock])
                if img is not None:
                    pbr[key] = {"image": images.ref(img), "channel": ch}
    d["slots"], d["pbr"] = slots, pbr
    return d


def do_extract(job):
    open_file(job["input"])
    out_dir = job["out_dir"]
    scene = bpy.context.scene
    warnings, arrays, parts = [], {}, {}
    images = Images(out_dir)
    if bpy.context.view_layer.objects.active and bpy.context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for ob in scene.objects:
        for mod in ob.modifiers:
            if mod.type == "ARMATURE":
                mod.show_viewport = False
        if ob.type == "ARMATURE":
            ob.data.pose_position = "REST"
    deps = bpy.context.evaluated_depsgraph_get()
    deps.update()

    roots = {}
    # Une pièce prise sur un autre char apporte sa racine, renommée « WOT_Hull.001 » : le nom exact est celui du char.
    for ob in sorted(scene.objects, key=lambda o: o.name != base_name(o.name)):
        if ob.type in {"EMPTY", "ARMATURE"} and base_name(ob.name).startswith(ROOT_PREFIX):
            name = base_name(ob.name)[len(ROOT_PREFIX):]
            if name in roots:
                continue
            roots[name] = ob
            parts[name] = {"meshes": [], "locators": [], "bones": [], "offset": list(ob.matrix_world.translation),
                           "scale": list(ob.matrix_world.to_scale())}
    by_root = {ob.name: n for n, ob in roots.items()}

    def part_of(ob):
        r = find_root(ob)
        if r is not None and (r.name in by_root or ob.type != "MESH"):
            return by_root.get(r.name)
        # Sans racine, ou encore accroché à la racine de son ancien char : la collection décide.
        for c in ob.users_collection:
            if base_name(c.name) in roots:
                return base_name(c.name)
        return None

    materials = {}
    count = 0
    # Les noms exacts passent avant leurs copies « .001 » (pièces collées depuis un autre char).
    for ob in sorted(scene.objects, key=lambda o: o.name != base_name(o.name)):
        if ob.type == "EMPTY":
            name = base_name(ob.name)
            p = part_of(ob)
            if p and not name.startswith(ROOT_PREFIX) and ob.instance_type == "NONE":
                rel = roots[p].matrix_world.inverted() @ ob.matrix_world
                loc, rot, _ = rel.decompose()
                parts[p]["locators"].append({"name": name, "matrix": [list(r) for r in Matrix.LocRotScale(loc, rot, None)]})
            continue
        if ob.type == "ARMATURE":
            p = part_of(ob)
            if p:
                rel = roots[p].matrix_world.inverted() @ ob.matrix_world
                known = {b["name"] for b in parts[p]["bones"]}
                for b in ob.data.bones:
                    if b.name in known:
                        continue  # squelette d'un autre char : il ne doit pas déplacer les pivots
                    parts[p]["bones"].append({"name": b.name, "head": list(rel @ b.head_local)})
            continue
        if ob.type not in {"MESH", "CURVE", "SURFACE", "FONT"} or any(c.name.startswith("glTF_not_exported") for c in ob.users_collection):
            continue
        p = part_of(ob)
        if ob.hide_render:
            if p is not None:
                warnings.append("« %s » est ignoré : il est désactivé pour le rendu (icône d'appareil photo dans la liste des objets)." % ob.name)
            continue
        if p is None:
            warnings.append("« %s » est ignoré : il n'est rattaché à aucune pièce. Sélectionne-le, touche M, puis choisis Hull, Turret, Gun ou Chassis." % ob.name)
            continue
        ev = ob.evaluated_get(deps)
        me = ev.to_mesh(preserve_all_data_layers=True, depsgraph=deps)
        if me is None:
            continue
        me.calc_loop_triangles()
        nt = len(me.loop_triangles)
        if nt == 0:
            ev.to_mesh_clear()
            continue
        mw = np.array(roots[p].matrix_world.inverted() @ ob.matrix_world, np.float64)
        co = np.empty(len(me.vertices) * 3, np.float32)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
        loops = np.empty(nt * 3, np.int32)
        me.loop_triangles.foreach_get("loops", loops)
        lv = np.empty(len(me.loops), np.int32)
        me.loops.foreach_get("vertex_index", lv)
        tm = np.empty(nt, np.int32)
        me.loop_triangles.foreach_get("material_index", tm)
        nr = np.empty(len(me.loops) * 3, np.float32)
        me.corner_normals.foreach_get("vector", nr)
        nm = np.linalg.inv(mw[:3, :3]).T
        nr = nr.reshape(-1, 3) @ nm.T
        k = "m%d" % count
        count += 1
        flip = np.linalg.det(mw[:3, :3]) < 0
        arrays[k + "_pos"] = co.astype(np.float32)
        arrays[k + "_loopv"] = lv[loops].reshape(-1, 3)
        arrays[k + "_nrm"] = nr[loops].reshape(-1, 3, 3).astype(np.float32)
        arrays[k + "_mat"] = tm
        uvs = []
        for layer in me.uv_layers:
            uv = np.empty(len(me.loops) * 2, np.float32)
            layer.uv.foreach_get("vector", uv)
            uvs.append((layer.name, uv.reshape(-1, 2)[loops].reshape(-1, 3, 2)))
        second = next((i for i, (n, _) in enumerate(uvs) if n.lower().startswith("uv2")), 1 if len(uvs) > 1 else -1)
        first = next((i for i in range(len(uvs)) if i != second), -1)
        if first >= 0:
            arrays[k + "_uv"] = uvs[first][1]
        else:
            warnings.append("« %s » n'a pas de dépliage UV : ses textures seront unies." % ob.name)
            arrays[k + "_uv"] = np.zeros((nt, 3, 2), np.float32)
        if second >= 0:
            arrays[k + "_uv2"] = uvs[second][1]
        if len(me.color_attributes):
            ca = me.color_attributes[0]
            n = len(ca.data)
            col = np.empty(n * 4, np.float32)
            ca.data.foreach_get("color_srgb", col)
            col = col.reshape(-1, 4)
            arrays[k + "_col"] = (col[loops] if ca.domain == "CORNER" else col[lv[loops]]).reshape(-1, 3, 4)
        groups = [g.name for g in ob.vertex_groups]
        if groups:
            bi = np.full((len(me.vertices), 4), -1, np.int32)
            bw = np.zeros((len(me.vertices), 4), np.float32)
            for i, v in enumerate(me.vertices):
                top = sorted(((g.weight, g.group) for g in v.groups if g.weight > 1e-4), reverse=True)[:4]
                for j, (w, g) in enumerate(top):
                    bi[i, j], bw[i, j] = g, w
            arrays[k + "_bi"], arrays[k + "_bw"] = bi, bw
        names = []
        for slot in ob.material_slots:
            m = slot.material
            if m is None:
                names.append(None)
                continue
            names.append(m.name)
            if m.name not in materials:
                materials[m.name] = read_material(m, images)
        skinned = ob.get("wot_skinned")
        parts[p]["meshes"].append({"key": k, "name": ob.name, "materials": names, "groups": groups, "flip": bool(flip), "origin": str(ob.get("wot_mesh") or ""),
                                   "from": str(ob.get("wot_from") or ""),
                                   "skinned": None if skinned is None else bool(skinned)})
        ev.to_mesh_clear()
    np.savez(os.path.join(out_dir, "arrays.npz"), **arrays)
    return {"parts": parts, "materials": materials, "warnings": warnings, "project_id": scene.get("wot_project", ""),
            "blender": bpy.app.version_string}


def main():
    job_path = sys.argv[sys.argv.index("--") + 1]
    with open(job_path, encoding="utf-8") as f:
        job = json.load(f)
    try:
        result = {"ok": True, "result": {"build": do_build, "extract": do_extract}[job["action"]](job)}
    except Exception as exc:
        traceback.print_exc()
        result = {"ok": False, "error": str(exc), "trace": traceback.format_exc()}
    with open(job["result"], "w", encoding="utf-8") as f:
        json.dump(result, f)


main()
