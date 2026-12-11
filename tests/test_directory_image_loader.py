"""Folder navigation API tests, without loading ComfyUI or torch."""
import asyncio
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


def load_node():
    routes = SimpleNamespace(get=lambda _: lambda handler: handler)
    modules = {
        "numpy": SimpleNamespace(), "torch": SimpleNamespace(),
        "PIL": SimpleNamespace(Image=None, ImageOps=None),
        "aiohttp": SimpleNamespace(web=SimpleNamespace(json_response=lambda data, status=200: (status, data))),
        "server": SimpleNamespace(PromptServer=SimpleNamespace(instance=SimpleNamespace(routes=routes))),
    }
    spec = importlib.util.spec_from_file_location(
        "directory_image_under_test", Path(__file__).parents[1] / "nodes/directory_image_loader.py"
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


class DirectoryBrowserTests(unittest.TestCase):
    def setUp(self):
        self.node = load_node()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_parent_children_images_and_natural_order(self):
        for name in ["folder10", "folder2", "zażółć & #"]:
            (self.root / name).mkdir()
        for name in ["image10.PNG", "image2.jpg", "notes.txt"]:
            (self.root / name).touch()
        (self.root / "folder2" / "nested.png").touch()
        result = self.node._browse_directory(str(self.root))
        self.assertEqual([item["name"] for item in result["directories"]], ["folder2", "folder10", "zażółć & #"])
        self.assertEqual(result["images"], ["image2.jpg", "image10.PNG"])
        child = self.node._browse_directory(result["directories"][0]["path"])
        self.assertEqual(child["parent"], result["directory"])
        self.assertEqual(child["images"], ["nested.png"])
        self.assertEqual(self.node._list_images(str(self.root)), result["images"])

    def test_list_images_sort_orders(self):
        for name, mtime in [("b10.png", 300), ("b2.png", 100), ("a.png", 200), ("c.png", 200)]:
            (self.root / name).touch()
            os.utime(self.root / name, (mtime, mtime))
        listed = lambda sort: self.node._list_images(str(self.root), sort)
        self.assertEqual(listed("name A→Z"), ["a.png", "b2.png", "b10.png", "c.png"])
        self.assertEqual(listed("name Z→A"), ["c.png", "b10.png", "b2.png", "a.png"])
        self.assertEqual(listed("date modified: newest first"), ["b10.png", "a.png", "c.png", "b2.png"])
        self.assertEqual(listed("date modified: oldest first"), ["b2.png", "a.png", "c.png", "b10.png"])
        self.assertEqual(self.node._list_images(str(self.root)), listed("name A→Z"))

    def test_empty_directory_and_roots(self):
        result = self.node._browse_directory(str(self.root))
        self.assertEqual((result["directories"], result["images"]), ([], []))
        roots = self.node._browse_directory("")
        self.assertIsNone(roots["parent"])
        self.assertTrue(roots["directories"])
        root = self.node._browse_directory(self.root.anchor)
        self.assertEqual(root["parent"], "")
        self.assertEqual(root["directory"], os.path.abspath(self.root.anchor))

    def test_api_distinguishes_missing_and_unreadable_folder(self):
        request = SimpleNamespace(query={"directory": str(self.root / "missing")})
        status, data = asyncio.run(self.node.szandor_browse_directory(request))
        self.assertEqual(status, 404)
        self.assertIn("error", data)
        request.query["directory"] = str(self.root)
        with patch.object(self.node.os, "scandir", side_effect=PermissionError):
            self.assertEqual(asyncio.run(self.node.szandor_browse_directory(request))[0], 403)
        self.assertEqual(asyncio.run(self.node.szandor_browse_directory(request))[0], 200)


class RandomModeAndInfoTests(unittest.TestCase):
    def setUp(self):
        self.node = load_node()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_avif_files_are_listed(self):
        for name in ["a.avif", "b.AVIF", "c.png", "d.txt"]:
            (self.root / name).touch()
        self.assertEqual(self.node._list_images(str(self.root)), ["a.avif", "b.AVIF", "c.png"])

    def test_seed_pick_is_seed_mod_count_in_sort_order(self):
        for i in range(20):
            (self.root / f"img{i}.png").touch()
        pick = lambda seed: self.node._seed_pick(str(self.root), "name A→Z", seed)
        self.assertEqual(pick(123), pick(123))
        self.assertEqual(pick(123), ("img3.png", 3, 20))
        self.assertEqual(pick(124)[0], "img4.png")  # increment = next image
        self.assertEqual(pick(19)[0], "img19.png")
        self.assertEqual(pick(20)[0], "img0.png")  # wraps around
        self.assertEqual(self.node._seed_pick(str(self.root), "name Z→A", 0)[0], "img19.png")
        self.assertEqual({pick(seed)[0] for seed in range(20)}, set(self.node._list_images(str(self.root))))
        self.assertEqual(self.node._seed_pick(str(self.root / "missing"), "name A→Z", 1), ("", -1, 0))
        self.assertEqual(pick(2**64 - 1)[2], 20)

    def test_validate_inputs_in_seed_mode_ignores_filename(self):
        validate = self.node.SzandorDirectoryImageLoader.VALIDATE_INPUTS
        self.assertIn("No supported images", validate(str(self.root), "", mode="by seed"))
        (self.root / "x.webp").touch()
        self.assertTrue(validate(str(self.root), "", mode="by seed"))
        self.assertIn("No image selected", validate(str(self.root), ""))

    def test_image_info_and_text(self):
        from PIL import Image
        path = self.root / "photo.png"
        Image.new("RGBA", (40, 30)).save(path)
        with patch.object(self.node, "Image", Image):
            info = self.node._image_info(str(path))
        self.assertEqual((info["width"], info["height"], info["format"], info["mode"]), (40, 30, "PNG", "RGBA"))
        self.assertTrue(info["size"].endswith(" B"))
        text = self.node._info_text(str(self.root), "photo.png", info, (4, 10, 77))
        self.assertIn("resolution: 40 × 30", text)
        self.assertIn("format: PNG (RGBA)", text)
        self.assertIn("seed pick: 5 / 10 (seed 77)", text)
        self.assertEqual(self.node._format_size(2048), "2.0 KB")
        self.assertEqual(self.node._format_size(5 * 1024 ** 3), "5.0 GB")

    def test_image_info_swaps_size_for_exif_rotation(self):
        from PIL import Image
        path = self.root / "rotated.jpg"
        exif = Image.Exif()
        exif[0x0112] = 6
        Image.new("RGB", (40, 30)).save(path, exif=exif)
        with patch.object(self.node, "Image", Image):
            info = self.node._image_info(str(path))
        self.assertEqual((info["width"], info["height"]), (30, 40))

    def test_image_info_reports_unreadable_file(self):
        from PIL import Image
        path = self.root / "broken.avif"
        path.write_bytes(b"not an image")
        with patch.object(self.node, "Image", Image):
            info = self.node._image_info(str(path))
        self.assertIn("error", info)
        self.assertIn("size: 12 B", self.node._info_text(str(self.root), "broken.avif", info))

    def test_pick_and_info_api(self):
        (self.root / "only.png").touch()
        request = SimpleNamespace(query={"directory": str(self.root), "seed": "5"})
        status, data = asyncio.run(self.node.szandor_dir_image_pick(request))
        self.assertEqual((status, data), (200, {"filename": "only.png", "index": 0, "count": 1}))
        request.query["seed"] = "abc"
        self.assertEqual(asyncio.run(self.node.szandor_dir_image_pick(request))[0], 400)
        missing = SimpleNamespace(query={"directory": str(self.root), "filename": "../x.png"})
        self.assertEqual(asyncio.run(self.node.szandor_dir_image_info(missing))[0], 404)


if __name__ == "__main__":
    unittest.main()
