"""Exercise both native request shapes and Designer 16.1 'info' records."""
import unittest

from bake_sets import mesh_paths, select_set


class SelectSetTests(unittest.TestCase):
    def test_bake_selected_uses_exact_full_project_names(self):
        single = {"texture_sets": ["Stone"]}
        self.assertEqual(select_set(single), ("Stone", False))
        self.assertEqual(select_set(single, "Stone"), ("Stone", False))
        multi = {"texture_sets": ["Stone", "Wood"], "rebake_texture_sets": ["Wood"]}
        with self.assertRaisesRegex(ValueError, "--set"):
            select_set(multi)
        self.assertEqual(select_set(multi, "Wood"), ("Wood", True))
        for invalid in ("", " Wood", "wood", "M_Wood", "Mat", 1):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                select_set(multi, invalid)

    def test_create_update_cross_check_low_and_bake_receipt(self):
        request = dict(action="CREATE", low_hashes={"Wood": "w"},
                       bake_settings_result={"texture_sets": {"Wood": {}}})
        self.assertEqual(select_set(request), ("Wood", False))
        request.update(action="UPDATE", low_hashes={"Stone": "s", "Wood": "w"})
        with self.assertRaisesRegex(ValueError, "--set"):
            select_set(request)
        self.assertEqual(select_set(request, "Wood"), ("Wood", True))
        with self.assertRaises(ValueError):
            select_set(request, "Stone")
        request["bake_settings_result"]["texture_sets"]["Other"] = {}
        with self.assertRaises(ValueError):
            select_set(request, "Wood")

    def test_invalid_or_ambiguous_identity_is_never_inferred(self):
        request = dict(low_hashes={"Stone": "s"}, bake_settings_result={"texture_sets": {"Stone": {}}})
        for invalid in (None, {}, {"low_hashes": {"Stone": "s"}},
                        {"bake_settings_result": request["bake_settings_result"]},
                        dict(request, texture_sets=["Wood"]), dict(request, low_hashes={}),
                        dict(request, bake_settings_result={}), dict(request, bake_settings_result=None),
                        dict(request, bake_settings_result={"texture_sets": {}})):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                select_set(invalid)
        for invalid in (None, "", "Stone", [], [" "], ["Stone", "Stone"],
                        ["Stone", "M_Stone"], ["Stone", None], ["Stone", "Wood\n"]):
            with self.subTest(names=invalid), self.assertRaises(ValueError):
                select_set(dict(request, texture_sets=invalid), "Stone")


def mesh(label, material):
    return f"""  Mesh: {label}_001
    Path: /root/{label}/{label}_001
    Number of vertices: 4
    Number of faces: 2
    Material ID: {material}
    UV 0:
      Contained within unit square: 1
      Number of points: 6
      UV tiles : 0x0
      Udim tiles : 1001
    Bounding box:
      Minimal point: (1.4,0,-1.024)
"""


PLATE = mesh("Metal_Plate_01_low", "M_Metal_Plate_01")
WELD = mesh("Metal_Weld_01_low", "M_Metal_Weld_01")
HEADER = '[WARNING][USD]Deprecated option\nFile "Metal_Trim_01_low.fbx":\n'
SUMMARY = "  UV set 0\n    UV tiles : 0x0 \n    Udim tiles : 1001 \n"


class MeshPathTests(unittest.TestCase):
    def test_exact_material_not_mesh_name(self):
        other = mesh("Another piece", "M_Metal_Weld_01")
        near = mesh("Metal_Weld_01", "M_Metal_Weld_011")
        info = (HEADER + PLATE + WELD + other + near + SUMMARY).replace("\n", "\r\n")
        self.assertEqual(mesh_paths(info, "Metal_Weld_01"),
                         ["/root/Metal_Weld_01_low/Metal_Weld_01_low_001",
                          "/root/Another piece/Another piece_001"])
        self.assertEqual(mesh_paths(mesh("part", "재질 하나"), "재질 하나"), ["/root/part/part_001"])
        for wrong in ("Metal", "metal_weld_01", "Metal Weld 01"):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                mesh_paths(info, wrong)

    def test_ambiguous_or_incomplete_scene_is_rejected(self):
        for invalid in ("", SUMMARY, PLATE + PLATE, PLATE + HEADER + WELD,
                        PLATE + mesh("duplicate", "Metal_Plate_01"),
                        PLATE + WELD.replace("  Mesh:", " Mesh:"),
                        PLATE + WELD.replace("Material ID:", "Material:"),
                        PLATE.replace("Path: /root", "Path: root"),
                        PLATE.replace("Path:", "Path: /one\n    Path:"),
                        PLATE.replace("Material ID:", "Material ID: Other\n    Material ID:"),
                        PLATE.replace("Metal_Plate", "Metal_\ufffd")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                mesh_paths(HEADER + invalid + SUMMARY, "Metal_Plate_01")

    def test_only_selected_base_uv_must_be_1001(self):
        second = "    UV 1:\n      UV tiles : 1x0\n      Udim tiles : 1002\n"
        info = PLATE + second + WELD.replace("1001", "1002")
        self.assertEqual(mesh_paths(info, "Metal_Plate_01"),
                         ["/root/Metal_Plate_01_low/Metal_Plate_01_low_001"])
        for invalid in (PLATE.replace("0x0", "0x0 1x0"), PLATE.replace("1001", "1001 1002"),
                        PLATE.replace("1001", "1002"), PLATE.replace("UV 0:", "UV 1:"),
                        PLATE.replace("Udim tiles", "Tiles"), PLATE + second.replace("UV 1:", "UV 0:")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                mesh_paths(invalid + SUMMARY, "Metal_Plate_01")
