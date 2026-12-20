"""弱視友善高對比插畫庫與 100% 動作／音效覆蓋守門測試。

未來只要新增任何音效 cue 或事件但忘記在 ``visual_catalog.py`` 登記圖片，
這個測試就會直接 FAIL，確保弱視朋友永遠看得到對應的高對比插畫。
"""

from __future__ import annotations

import os
import random
import re
import sys
import tempfile
import unittest

from PIL import Image

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
	sys.path.insert(0, ROOT)

from globalPlugins.nvdaCat.interactions import CatController
from globalPlugins.nvdaCat.storage import CatStorage
from globalPlugins.nvdaCat.visual_catalog import (
	CUE_VISUAL_MAP,
	EVENT_VISUAL_MAP,
	SPRITE_IDS,
	get_sprite_path,
	resolve_visual_for_cue,
	resolve_visual_for_event,
)


class TestVisualCatalog(unittest.TestCase):
	"""驗證 16 張高對比透明 PNG 品質、全部 73 個音效覆蓋與預設關閉設定。"""

	def test_all_16_sprites_exist_and_are_valid_transparent_pngs(self) -> None:
		self.assertEqual(len(SPRITE_IDS), 16)
		for sid in SPRITE_IDS:
			path = get_sprite_path(sid)
			self.assertTrue(os.path.isfile(path), f"Missing sprite: {path}")
			with Image.open(path) as img:
				self.assertEqual(img.mode, "RGBA", sid)
				self.assertLessEqual(img.width, 400, sid)
				self.assertLessEqual(img.height, 400, sid)
				alpha = img.getchannel("A")
				min_a, max_a = alpha.getextrema()
				self.assertEqual(min_a, 0, f"{sid} must have transparent background")
				self.assertEqual(max_a, 255, f"{sid} must have opaque foreground")

	def test_every_audio_cue_has_a_registered_visual_sprite(self) -> None:
		audio_py = os.path.join(ROOT, "globalPlugins", "nvdaCat", "audio_engine.py")
		with open(audio_py, "r", encoding="utf-8") as fh:
			text = fh.read()
		base_cues = set(re.findall(r'cue == "([a-z0-9_]+)"', text))
		life_block = text.split("builders = {")[1].split("}")[0]
		life_cues = set(re.findall(r'"([a-z0-9_]+)":', life_block))
		all_cues = base_cues | life_cues
		self.assertGreaterEqual(len(all_cues), 73)

		missing = sorted(c for c in all_cues if c not in CUE_VISUAL_MAP)
		self.assertEqual(missing, [], f"Audio cues missing visual mapping: {missing}")

		for cue, spec in CUE_VISUAL_MAP.items():
			self.assertIn(spec.sprite_id, SPRITE_IDS, f"{cue} -> {spec.sprite_id}")
			self.assertTrue(os.path.isfile(get_sprite_path(spec.sprite_id)), cue)

	def test_every_event_mapping_resolves_to_valid_sprite_and_away_override(self) -> None:
		for ev, spec in EVENT_VISUAL_MAP.items():
			self.assertIn(spec.sprite_id, SPRITE_IDS, f"{ev} -> {spec.sprite_id}")
			self.assertTrue(os.path.isfile(get_sprite_path(spec.sprite_id)), ev)
		# 外出遊蕩時不管什麼音效或事件都必須顯示空門墊
		self.assertEqual(resolve_visual_for_cue("purr_soft", is_away=True).sprite_id, "away_mat")
		self.assertEqual(resolve_visual_for_event("woke_up", is_away=True).sprite_id, "away_mat")

	def test_overlay_defaults_off_and_persists_settings_callback(self) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			save_path = os.path.join(tmp, "nvdaCat_save.json")
			ctrl = CatController(
				storage=CatStorage(save_path),
				rng=random.Random(1),
				clock=lambda: 1700000000.0,
				hour_provider=lambda: 10,
				date_provider=lambda: "2026-12-20",
			)
			self.assertEqual(ctrl.profile.preferences.overlay_size, "off")
			self.assertEqual(ctrl.profile.preferences.overlay_theme, "color")
			self.assertTrue(ctrl.profile.preferences.overlay_caption)

			seen_cfg = []
			ctrl.set_visual_callbacks(on_config=lambda s, t, c: seen_cfg.append((s, t, c)))
			ctrl.apply_settings(
				master_volume=0.8,
				ducking_ratio=0.25,
				presence_level="normal",
				weather_mode="auto_season",
				narration_enabled=True,
				keyboard_mischief_enabled=False,
				midnight_zoomies_enabled=True,
				owner_birthday="",
				custom_sounds_dir="",
				overlay_size="large",
				overlay_theme="high_contrast",
				overlay_caption=False,
			)
			self.assertEqual(seen_cfg, [("large", "high_contrast", False)])

			ctrl2 = CatController(
				storage=CatStorage(save_path),
				rng=random.Random(1),
				clock=lambda: 1700000000.0,
				hour_provider=lambda: 10,
				date_provider=lambda: "2026-12-20",
			)
			self.assertEqual(ctrl2.profile.preferences.overlay_size, "large")
			self.assertEqual(ctrl2.profile.preferences.overlay_theme, "high_contrast")
			self.assertFalse(ctrl2.profile.preferences.overlay_caption)
			ctrl.shutdown()
			ctrl2.shutdown()


if __name__ == "__main__":
	unittest.main()
