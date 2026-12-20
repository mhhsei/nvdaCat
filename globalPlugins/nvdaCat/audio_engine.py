"""全房間 3D 雙耳空間音效與語音避讓引擎。

這個模組把貓咪放進你耳機裡的一整個房間舞台（左右 -3 到 +3 公尺、前後 -3 到 +3 公尺）：
1. 優先讀取 sounds/ 資料夾內的真實 .wav 貓咪錄音；找不到時也能現場合成自然寫實的貓咪與環境音。
2. 每次播音都會隨機做正負 5% 的細微音高與速度變化，聽起來不會像機器人一直重複同一段。
3. 依據貓咪在房間裡的 X、Y 座標算出左右耳音量差、微秒級時間差與遠處悶音效果。
4. 嚴格限制最大峰值音量（安全天花板），戴耳機時絕對不會突然爆音嚇到人。
5. 當 NVDA 正在說話時，貓咪音量會自動壓低到設定比例（預設 25%），講完後自然恢復。
6. 所有音效都在背景執行緒排隊播放，絕不卡住 NVDA 主執行緒；也不會反過來壓低使用者的音樂。
"""

from __future__ import annotations

import array
import ctypes
from dataclasses import dataclass
import math
import os
import queue
import random
import sys
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple
import warnings
import wave

try:
	with warnings.catch_warnings():
		warnings.simplefilter("ignore", DeprecationWarning)
		import audioop  # Python 內建 C 層級音訊處理模組，渲染速度比純 Python 迴圈快十倍以上
except ImportError:
	audioop = None  # type: ignore[assignment]

try:
	import logHandler
except Exception:
	logHandler = None  # type: ignore[assignment]

try:
	import addonHandler
	addonHandler.initTranslation()
except Exception:
	def _(text: str) -> str:
		"""當程式在單元測試或 NVDA 暫存目錄執行時，直接回傳原始文字。"""
		return text


DEFAULT_SAMPLE_RATE = 22050
MAX_SAFE_PEAK = 0.45  # 安全音量天花板，確保戴耳機不會爆音嚇到人

# 會讓人明顯感覺「貓在一直叫」的被動喵叫／呼喚音效，納入全域冷卻保護範圍
PASSIVE_VOCAL_CUES: Tuple[str, ...] = (
	"meow_happy",
	"meow_curious",
	"meow_lazy",
	"meow_complain",
	"trill_greet",
	"welcome_home",
)


def _debug_audio_log(message: str) -> None:
	"""僅在 NVDA 開啟 DEBUG 紀錄時寫入輕量播音追蹤，方便日後查明為何出聲或被抑制。"""
	if logHandler is None:
		return
	try:
		logger = logHandler.log
		if logger.isEnabledFor(logger.DEBUG):
			logger.debug(f"nvdaCat audio: {message}")
	except Exception:
		pass


@dataclass(frozen=True)
class RoomPosition:
	"""代表貓咪在房間裡的位置：x 負左正右（-3..3），y 正前負後（-3..3）。"""

	x: float = 0.0
	y: float = 0.6


def _clamp_float(value: float, low: float, high: float) -> float:
	"""將浮點數限制在指定安全範圍內。"""
	return max(low, min(high, value))


def _resample_with_jitter(samples: List[float], ratio: float) -> List[float]:
	"""利用線性內插對聲音做微幅變速變調，消除重複聽同一音效的機械感。"""
	if not samples or abs(ratio - 1.0) < 0.002:
		return list(samples)
	out_len = max(1, int(len(samples) / ratio))
	last_idx = len(samples) - 1
	result: List[float] = []
	for i in range(out_len):
		src_pos = i * ratio
		idx = int(src_pos)
		if idx >= last_idx:
			result.append(samples[last_idx])
		else:
			frac = src_pos - idx
			val = samples[idx] * (1.0 - frac) + samples[idx + 1] * frac
			result.append(val)
	return result


def _lowpass_muffle(samples: List[float], alpha: float) -> List[float]:
	"""當貓咪跑到你身後或房間遠處時，加上柔和低通濾波模擬空氣與牆角悶音感。"""
	if not samples or alpha >= 0.99:
		return samples
	filtered: List[float] = []
	prev = 0.0
	for sample in samples:
		prev = prev + alpha * (sample - prev)
		filtered.append(prev)
	return filtered


def _apply_envelope(samples: List[float], attack_sec: float, release_sec: float, sample_rate: int) -> List[float]:
	"""替音效加上平滑的淡入與淡出，避免聲音起頭或結尾出現刺耳的劈啪聲。"""
	n = len(samples)
	if n == 0:
		return samples
	attack_n = min(n // 2, max(1, int(attack_sec * sample_rate)))
	release_n = min(n // 2, max(1, int(release_sec * sample_rate)))
	out = list(samples)
	for i in range(attack_n):
		out[i] *= i / attack_n
	for i in range(release_n):
		out[n - 1 - i] *= i / release_n
	return out


def _biquad_bandpass(samples: List[float], center_hz: float, q: float, sample_rate: int) -> List[float]:
	"""利用二階共振濾波器模擬貓咪口腔／喉嚨的聲道共振峰，去除純電子音的生硬感。"""
	if not samples or center_hz <= 0 or q <= 0:
		return list(samples)
	w0 = 2.0 * math.pi * min(center_hz, sample_rate * 0.42) / sample_rate
	alpha = math.sin(w0) / (2.0 * q)
	cos_w0 = math.cos(w0)
	b0 = alpha
	b2 = -alpha
	a0 = 1.0 + alpha
	a1 = -2.0 * cos_w0
	a2 = 1.0 - alpha

	inv_a0 = 1.0 / a0
	b0 *= inv_a0
	b2 *= inv_a0
	a1 *= inv_a0
	a2 *= inv_a0

	x1 = x2 = y1 = y2 = 0.0
	out: List[float] = []
	for x0 in samples:
		y0 = b0 * x0 + b2 * x2 - a1 * y1 - a2 * y2
		x2, x1 = x1, x0
		y2, y1 = y1, y0
		out.append(y0)
	return out


def _apply_room_acoustics(
	samples: List[float],
	acoustic_env: str,
	sample_rate: int,
	room_scale: float = 1.0,
) -> List[float]:
	"""依貓咪所在的空間材質與房間大小加上真實聲學效果：紙箱悶音或可隨擴建變寬敞的短殘響。"""
	if not samples or acoustic_env == "intimate":
		return samples

	if acoustic_env == "enclosed":
		# 紙箱或角落內：高頻被紙板吸掉變成悶悶的聲音，並帶有一點點箱內短共振
		muffled = _lowpass_muffle(samples, 0.28)
		tap_delay = max(1, int(0.0045 * sample_rate))
		out = list(muffled)
		for i in range(tap_delay, len(out)):
			out[i] += 0.24 * muffled[i - tap_delay]
		return out

	if acoustic_env == "room_reverb":
		# 房間遠處牆角：早期反射延遲時間與比例會隨房間擴建尺度（room_scale）自然拉開
		scale = _clamp_float(room_scale, 0.6, 1.5)
		gain_mult = min(1.25, 0.78 + 0.25 * scale)
		taps = (
			(max(1, int(0.014 * scale * sample_rate)), 0.22 * gain_mult),
			(max(1, int(0.027 * scale * sample_rate)), 0.14 * gain_mult),
			(max(1, int(0.041 * scale * sample_rate)), 0.08 * gain_mult),
		)
		pad_tail = taps[-1][0]
		out = list(samples) + [0.0] * pad_tail
		for delay_n, gain in taps:
			for i, val in enumerate(samples):
				out[i + delay_n] += val * gain
		return out

	if acoustic_env == "behind_door":
		# 隔著一扇房門：大幅切掉高頻變成門外悶音，並加上走廊反射與明顯音量衰減
		muffled = _lowpass_muffle(samples, 0.18)
		tap_delay = max(1, int(0.018 * sample_rate))
		out = [v * 0.45 for v in muffled] + [0.0] * tap_delay
		for i, val in enumerate(muffled):
			out[i + tap_delay] += val * 0.08
		return out

	return samples


def _mono_floats_to_pcm16(samples: List[float]) -> bytes:
	"""將單聲道浮點數波形快速轉成 16-bit PCM 位元組，供 C 層級音訊處理使用。"""
	if not samples:
		return b""
	arr = array.array("h", (int(max(-1.0, min(1.0, s)) * 32767.0) for s in samples))
	return arr.tobytes()


def _pcm16_lowpass(pcm: bytes, passes: int = 1) -> bytes:
	"""利用 C 層級 audioop 執行一階低通濾波，零 Python 迴圈就能消除尖銳高頻。"""
	if audioop is None or len(pcm) < 4 or passes <= 0:
		return pcm
	cur = pcm
	for _ in range(passes):
		half = audioop.mul(cur, 2, 0.5)
		shifted = b"\x00\x00" + half[:-2]
		cur = audioop.add(half, shifted, 2)
	return cur


def _pcm16_apply_acoustics(
	pcm: bytes,
	acoustic_env: str,
	sample_rate: int,
	room_scale: float = 1.0,
) -> bytes:
	"""在 C 層級套用空間聲學效果：紙箱悶音、隨擴建調整的房間早期反射或隔門衰減濾波。"""
	if audioop is None or not pcm or acoustic_env == "intimate":
		return pcm

	if acoustic_env == "enclosed":
		muffled = _pcm16_lowpass(pcm, passes=2)
		delay_bytes = max(1, int(0.0045 * sample_rate)) * 2
		if len(muffled) <= delay_bytes:
			return muffled
		echo = b"\x00" * delay_bytes + audioop.mul(muffled[:-delay_bytes], 2, 0.24)
		return audioop.add(muffled, echo, 2)

	if acoustic_env == "room_reverb":
		scale = _clamp_float(room_scale, 0.6, 1.5)
		gain_mult = min(1.25, 0.78 + 0.25 * scale)
		taps = (
			(max(1, int(0.014 * scale * sample_rate)) * 2, 0.22 * gain_mult),
			(max(1, int(0.027 * scale * sample_rate)) * 2, 0.14 * gain_mult),
			(max(1, int(0.041 * scale * sample_rate)) * 2, 0.08 * gain_mult),
		)
		pad_bytes = taps[-1][0]
		out = pcm + (b"\x00" * pad_bytes)
		total_len = len(out)
		for delay_b, gain in taps:
			scaled = audioop.mul(pcm, 2, gain)
			tail_pad = total_len - delay_b - len(scaled)
			tap_buf = (b"\x00" * delay_b) + scaled + (b"\x00" * max(0, tail_pad))
			out = audioop.add(out, tap_buf[:total_len], 2)
		return out

	if acoustic_env == "behind_door":
		# 隔門濾波：三層低通模擬門板吸音，加上 18ms 短走廊反射
		muffled = _pcm16_lowpass(pcm, passes=3)
		delay_b = max(1, int(0.018 * sample_rate)) * 2
		out = muffled + (b"\x00" * delay_b)
		echo = (b"\x00" * delay_b) + audioop.mul(muffled, 2, 0.16)
		return audioop.add(out, echo[: len(out)], 2)

	return pcm


def _synth_meow(
	sample_rate: int,
	duration: float,
	f_start: float,
	f_peak: float,
	f_end: float,
	amplitude: float,
) -> List[float]:
	"""利用鋸齒波聲門脈衝＋雙聲道共振峰濾波器合成更貼近真實貓咪的喵叫聲。"""
	total = max(1, int(duration * sample_rate))
	glottal: List[float] = []
	phase = 0.0
	for i in range(total):
		t = i / total
		sec = i / sample_rate
		if t < 0.35:
			k = t / 0.35
			freq = f_start + (f_peak - f_start) * math.sin(k * math.pi * 0.5)
		else:
			k = (t - 0.35) / 0.65
			freq = f_peak + (f_end - f_peak) * k
		# 加上細微自然抖音讓貓叫聲帶有人味與生動語氣
		freq *= 1.0 + 0.012 * math.sin(2.0 * math.pi * 5.5 * sec)
		phase = (phase + freq / sample_rate) % 1.0
		# 類聲帶脈衝波形（豐富泛音供後方共振峰雕塑）
		saw = 2.0 * phase - 1.0
		soft_pulse = saw * 0.55 + math.sin(2.0 * math.pi * phase) * 0.45
		glottal.append(soft_pulse)

	formant_1 = _biquad_bandpass(glottal, 720.0, 2.4, sample_rate)
	formant_2 = _biquad_bandpass(glottal, 1850.0, 3.2, sample_rate)
	blended = [
		(0.55 * formant_1[i] + 0.28 * formant_2[i] + 0.17 * glottal[i]) * amplitude
		for i in range(total)
	]
	return _apply_envelope(blended, 0.03, 0.08, sample_rate)


def _synth_purr(sample_rate: int, duration: float, amplitude: float) -> List[float]:
	"""利用 26 Hz 聲門脈衝經過胸腔共鳴濾波器，合成暖呼呼的真實貓咪呼嚕聲。"""
	total = max(1, int(duration * sample_rate))
	raw: List[float] = []
	for i in range(total):
		t = i / sample_rate
		breath = 0.55 + 0.45 * math.sin(2.0 * math.pi * 1.55 * t)
		# 26 Hz 脈衝觸發胸腔震動（用正弦與尖脈衝混合讓耳機聽得見低暖質感）
		pulse_phase = (26.0 * t) % 1.0
		glottal_pulse = math.exp(-pulse_phase * 5.0) - 0.35
		sub_hum = math.sin(2.0 * math.pi * 52.0 * t) * 0.4
		raw.append((glottal_pulse + sub_hum) * breath)

	chest = _biquad_bandpass(raw, 195.0, 1.8, sample_rate)
	mixed = [(0.65 * chest[i] + 0.35 * raw[i]) * amplitude for i in range(total)]
	return _apply_envelope(mixed, 0.08, 0.12, sample_rate)


def _synth_steps(sample_rate: int, count: int, interval: float, amplitude: float, rng: random.Random) -> List[float]:
	"""合成輕巧的貓掌踩在木地板或桌面上的連續腳步聲。"""
	step_len = int(interval * sample_rate)
	total = max(1, count * step_len)
	samples = [0.0] * total
	for step in range(count):
		offset = step * step_len
		tap_len = min(step_len, int(0.055 * sample_rate))
		base_f = 175.0 + rng.uniform(-25.0, 25.0)
		for i in range(tap_len):
			env = math.exp(-i / (0.012 * sample_rate))
			thud = math.sin(2.0 * math.pi * base_f * (i / sample_rate))
			pad = rng.uniform(-0.35, 0.35)
			samples[offset + i] += (0.7 * thud + 0.3 * pad) * env * amplitude
	return _apply_envelope(samples, 0.005, 0.02, sample_rate)


def _synth_rustle(sample_rate: int, duration: float, amplitude: float, rng: random.Random, crisp: bool = True) -> List[float]:
	"""合成翻垃圾袋、搖零食袋或貓咪舔毛撥弄的沙沙聲。"""
	total = max(1, int(duration * sample_rate))
	samples: List[float] = []
	prev = 0.0
	for i in range(total):
		t = i / sample_rate
		burst = 0.35 + 0.65 * abs(math.sin(2.0 * math.pi * 6.5 * t))
		noise = rng.uniform(-1.0, 1.0)
		if crisp:
			# 高通感覺的清脆塑膠袋沙沙聲
			val = (noise - 0.6 * prev) * 0.65
		else:
			# 較柔和的紙團／毛皮摩擦聲
			val = prev + 0.25 * (noise - prev)
		prev = noise
		samples.append(val * burst * amplitude)
	return _apply_envelope(samples, 0.02, 0.06, sample_rate)


def _synth_impact(sample_rate: int, f_ring: float, duration: float, amplitude: float, rng: random.Random) -> List[float]:
	"""合成敲擊、甩尾拍地板或杯子被推倒的瞬間撞擊聲。"""
	total = max(1, int(duration * sample_rate))
	samples: List[float] = []
	for i in range(total):
		t = i / sample_rate
		decay = math.exp(-t / max(0.03, duration * 0.25))
		ring = 0.6 * math.sin(2.0 * math.pi * f_ring * t) + 0.3 * math.sin(2.0 * math.pi * f_ring * 2.1 * t)
		crack = rng.uniform(-0.4, 0.4) * math.exp(-t / 0.02)
		samples.append((ring + crack) * decay * amplitude)
	return _apply_envelope(samples, 0.002, 0.04, sample_rate)


def _synth_lapping(sample_rate: int, count: int, amplitude: float, rng: random.Random) -> List[float]:
	"""合成貓咪在碗邊小口喝水時清脆有節奏的舔水聲。"""
	step_len = int(0.16 * sample_rate)
	total = max(1, count * step_len)
	samples = [0.0] * total
	for lap in range(count):
		offset = lap * step_len
		splash_len = min(step_len, int(0.075 * sample_rate))
		freq = 780.0 + rng.uniform(-70.0, 90.0)
		for i in range(splash_len):
			t = i / sample_rate
			env = math.exp(-t / 0.018)
			blip = math.sin(2.0 * math.pi * (freq + 420.0 * t * 10.0) * t)
			drop = rng.uniform(-0.25, 0.25)
			samples[offset + i] += (0.72 * blip + 0.28 * drop) * env * amplitude
	return _apply_envelope(samples, 0.004, 0.02, sample_rate)


def _synth_crunch(sample_rate: int, count: int, amplitude: float, rng: random.Random) -> List[float]:
	"""合成貓咪咬碎乾糧時咔滋咔滋的清脆咀嚼聲。"""
	step_len = int(0.19 * sample_rate)
	total = max(1, count * step_len)
	samples = [0.0] * total
	for bite in range(count):
		offset = bite * step_len
		bite_len = min(step_len, int(0.095 * sample_rate))
		prev = 0.0
		for i in range(bite_len):
			t = i / sample_rate
			env = math.exp(-t / 0.022) * (0.4 + 0.6 * abs(math.sin(2.0 * math.pi * 24.0 * t)))
			noise = rng.uniform(-1.0, 1.0)
			crisp = (noise - 0.7 * prev) * 0.85
			prev = noise
			samples[offset + i] += crisp * env * amplitude
	return _apply_envelope(samples, 0.003, 0.02, sample_rate)


def _synth_scratch_claws(sample_rate: int, strokes: int, amplitude: float, rng: random.Random) -> List[float]:
	"""合成貓爪抓過瓦楞紙貓抓板時一刷一刷的纖維摩擦聲。"""
	step_len = int(0.22 * sample_rate)
	total = max(1, strokes * step_len)
	samples = [0.0] * total
	for s_idx in range(strokes):
		offset = s_idx * step_len
		rake_len = min(step_len, int(0.13 * sample_rate))
		prev = 0.0
		for i in range(rake_len):
			t = i / rake_len
			env = math.sin(math.pi * t)
			grain = math.sin(2.0 * math.pi * (190.0 + 110.0 * t) * (i / sample_rate))
			scrape = rng.uniform(-1.0, 1.0) - 0.55 * prev
			prev = rng.uniform(-0.5, 0.5)
			samples[offset + i] += (0.45 * grain + 0.55 * scrape) * env * amplitude
	return _apply_envelope(samples, 0.005, 0.03, sample_rate)


def _synth_bell(sample_rate: int, amplitude: float) -> List[float]:
	"""合成項圈上小鈴鐺輕輕晃動時的清亮叮噹聲。"""
	total = max(1, int(0.28 * sample_rate))
	samples: List[float] = []
	for i in range(total):
		t = i / sample_rate
		env = math.exp(-t / 0.075)
		ring = (
			0.55 * math.sin(2.0 * math.pi * 2450.0 * t)
			+ 0.30 * math.sin(2.0 * math.pi * 3680.0 * t)
			+ 0.15 * math.sin(2.0 * math.pi * 5120.0 * t)
		)
		samples.append(ring * env * amplitude)
	return _apply_envelope(samples, 0.002, 0.03, sample_rate)


def _synth_ekekek(sample_rate: int, bursts: int, amplitude: float, rng: random.Random) -> List[float]:
	"""合成貓咪在窗台看小鳥時，嘴巴發出的「喀喀喀」狩獵彈舌聲。"""
	step_len = int(0.11 * sample_rate)
	total = max(1, bursts * step_len)
	samples = [0.0] * total
	for b in range(bursts):
		offset = b * step_len
		chirp_len = min(step_len, int(0.055 * sample_rate))
		f0 = 920.0 + rng.uniform(-80.0, 120.0)
		for i in range(chirp_len):
			t = i / sample_rate
			env = math.exp(-t / 0.015)
			tone = 0.65 * math.sin(2.0 * math.pi * f0 * t) + 0.35 * math.sin(2.0 * math.pi * (f0 * 1.8) * t)
			samples[offset + i] += tone * env * amplitude
	return _apply_envelope(samples, 0.003, 0.02, sample_rate)


def _synth_chime(sample_rate: int, amplitude: float) -> List[float]:
	"""合成番茄鐘時間到時，提醒主人起來喝水伸懶腰的柔和雙音提示鈴。"""
	note_len = int(0.24 * sample_rate)
	total = note_len * 2
	samples = [0.0] * total
	for note_idx, freq in enumerate((587.33, 880.0)):
		offset = note_idx * note_len
		for i in range(note_len):
			t = i / sample_rate
			env = math.exp(-t / 0.09)
			samples[offset + i] = (
				0.7 * math.sin(2.0 * math.pi * freq * t)
				+ 0.3 * math.sin(2.0 * math.pi * freq * 2.0 * t)
			) * env * amplitude
	return _apply_envelope(samples, 0.005, 0.04, sample_rate)


def _synth_ball_roll(sample_rate: int, duration: float, amplitude: float, rng: random.Random) -> List[float]:
	"""合成鈴鐺球在木地板上滾動的低沉轉動聲加上清脆叮噹聲。"""
	total = max(1, int(duration * sample_rate))
	samples: List[float] = []
	prev = 0.0
	for i in range(total):
		t = i / sample_rate
		roll_rumble = math.sin(2.0 * math.pi * 65.0 * t) * 0.35 + (prev + 0.2 * (rng.uniform(-0.5, 0.5) - prev))
		prev = roll_rumble * 0.3
		# 球每滾一圈，裡面的小鈴鐺就響一下
		bell_env = max(0.0, math.sin(2.0 * math.pi * 3.4 * t)) ** 6
		bell = math.sin(2.0 * math.pi * 2650.0 * t) * bell_env * 0.55
		samples.append((roll_rumble * 0.45 + bell) * amplitude)
	return _apply_envelope(samples, 0.02, 0.08, sample_rate)


def _synth_trill(sample_rate: int, duration: float, amplitude: float) -> List[float]:
	"""合成貓咪開心迎接主人時嘴唇震動的招牌「布嚕嚕～」幸福打招呼聲。"""
	total = max(1, int(duration * sample_rate))
	raw: List[float] = []
	phase = 0.0
	for i in range(total):
		progress = i / max(1, total - 1)
		t = i / sample_rate
		# 上揚語調配上 28Hz 喉頭小滾動震動，產生可愛的「布嚕～」感覺
		freq = 380.0 + (240.0 * progress)
		phase += 2.0 * math.pi * freq / sample_rate
		trill_mod = 0.55 + 0.45 * math.sin(2.0 * math.pi * 28.0 * t)
		wave_val = (0.65 * math.sin(phase) + 0.35 * math.sin(phase * 2.0)) * trill_mod
		raw.append(wave_val)
	shaped = _biquad_bandpass(raw, 880.0, 1.5, sample_rate)
	scaled = [s * amplitude for s in shaped]
	return _apply_envelope(scaled, 0.02, 0.08, sample_rate)


def _synth_wood_charm(sample_rate: int, amplitude: float) -> List[float]:
	"""合成原木小木球掛飾隨貓咪走動發出的溫潤咚咚木頭聲。"""
	total = max(1, int(0.24 * sample_rate))
	samples: List[float] = []
	for i in range(total):
		t = i / sample_rate
		hit1 = math.exp(-38.0 * t) * (math.sin(2.0 * math.pi * 640.0 * t) + 0.4 * math.sin(2.0 * math.pi * 920.0 * t))
		t2 = max(0.0, t - 0.09)
		hit2 = (math.exp(-42.0 * t2) * math.sin(2.0 * math.pi * 720.0 * t2)) if t >= 0.09 else 0.0
		samples.append((hit1 * 0.7 + hit2 * 0.5) * amplitude)
	return _apply_envelope(samples, 0.004, 0.03, sample_rate)


def _synthesize_cue_mono(cue: str, sample_rate: int, rng: random.Random) -> List[float]:
	"""依事件代號即時生成對應的單聲道寫實音效。"""
	if cue == "meow_happy":
		return _synth_meow(sample_rate, 0.36, 460.0, 680.0, 520.0, 0.32)
	if cue == "meow_curious":
		return _synth_meow(sample_rate, 0.24, 420.0, 640.0, 710.0, 0.28)
	if cue == "meow_lazy":
		return _synth_meow(sample_rate, 0.38, 390.0, 440.0, 320.0, 0.22)
	if cue == "meow_complain":
		return _synth_meow(sample_rate, 0.48, 520.0, 740.0, 430.0, 0.34)
	if cue == "purr_soft":
		return _synth_purr(sample_rate, 0.70, 0.20)
	if cue == "purr_loud":
		return _synth_purr(sample_rate, 0.90, 0.30)
	if cue == "nuzzle_purr":
		purr = _synth_purr(sample_rate, 0.75, 0.25)
		rub = _synth_rustle(sample_rate, 0.75, 0.10, rng, crisp=False)
		return [p + r for p, r in zip(purr, rub)]
	if cue == "tail_thump":
		return _synth_steps(sample_rate, 2, 0.17, 0.30, rng)
	if cue == "hiss_nip":
		return _synth_rustle(sample_rate, 0.26, 0.34, rng, crisp=True)
	if cue == "paw_steps":
		return _synth_steps(sample_rate, 4, 0.11, 0.26, rng)
	if cue == "paw_dash":
		return _synth_steps(sample_rate, 6, 0.065, 0.32, rng)
	if cue == "zoomies_run":
		return _synth_steps(sample_rate, 10, 0.052, 0.32, rng)
	if cue == "startled_run":
		return _synth_steps(sample_rate, 7, 0.055, 0.30, rng)
	if cue == "jump_desk":
		return _synth_steps(sample_rate, 2, 0.09, 0.32, rng)
	if cue == "welcome_home":
		steps = _synth_steps(sample_rate, 4, 0.075, 0.28, rng)
		chirp = _synth_meow(sample_rate, 0.24, 480.0, 720.0, 580.0, 0.30)
		return steps + chirp
	if cue == "treat_bag":
		return _synth_rustle(sample_rate, 0.45, 0.32, rng, crisp=True)
	if cue == "trash_rustle":
		return _synth_rustle(sample_rate, 0.55, 0.28, rng, crisp=True)
	if cue == "cardboard_rustle":
		return _synth_rustle(sample_rate, 0.50, 0.24, rng, crisp=False)
	if cue == "eat_crunch":
		return _synth_crunch(sample_rate, 5, 0.30, rng)
	if cue == "drink_lap":
		return _synth_lapping(sample_rate, 5, 0.26, rng)
	if cue == "litter_dig":
		return _synth_rustle(sample_rate, 0.60, 0.26, rng, crisp=True)
	if cue == "litter_scoop":
		return _synth_rustle(sample_rate, 0.48, 0.22, rng, crisp=False)
	if cue == "brush_fur":
		brush = _synth_rustle(sample_rate, 0.72, 0.18, rng, crisp=False)
		purr = _synth_purr(sample_rate, 0.72, 0.20)
		return [b + p for b, p in zip(brush, purr)]
	if cue == "scratch_post":
		return _synth_scratch_claws(sample_rate, 4, 0.28, rng)
	if cue == "collar_bell":
		return _synth_bell(sample_rate, 0.18)
	if cue == "bowl_clink":
		return _synth_impact(sample_rate, 1180.0, 0.20, 0.22, rng)
	if cue == "stretch_yawn":
		return _synth_meow(sample_rate, 0.46, 360.0, 520.0, 290.0, 0.20)
	if cue == "cup_telegraph":
		return _synth_impact(sample_rate, 540.0, 0.22, 0.26, rng)
	if cue == "cup_crash":
		return _synth_impact(sample_rate, 410.0, 0.55, 0.36, rng)
	if cue == "keyboard_patter":
		return _synth_steps(sample_rate, 6, 0.08, 0.28, rng)
	if cue == "sleepy_sigh":
		return _synth_rustle(sample_rate, 0.42, 0.16, rng, crisp=False)
	if cue == "ambient_groom":
		return _synth_rustle(sample_rate, 0.35, 0.14, rng, crisp=False)
	if cue == "gift_drop":
		return _synth_impact(sample_rate, 620.0, 0.24, 0.25, rng)
	if cue == "chirp_ekekek":
		return _synth_ekekek(sample_rate, 5, 0.26, rng)
	if cue == "knead_blanket":
		knead = _synth_steps(sample_rate, 6, 0.22, 0.18, rng)
		purr = _synth_purr(sample_rate, len(knead) / float(sample_rate), 0.24)
		return [k + p for k, p in zip(knead, purr)]
	if cue == "cat_sneeze":
		return _synth_rustle(sample_rate, 0.15, 0.30, rng, crisp=True)
	if cue == "cat_hiccup":
		return _synth_lapping(sample_rate, 2, 0.22, rng)
	if cue == "head_shake":
		return _synth_rustle(sample_rate, 0.24, 0.22, rng, crisp=False)
	if cue == "paw_lick":
		return _synth_rustle(sample_rate, 0.46, 0.16, rng, crisp=False)
	if cue == "ball_roll":
		return _synth_ball_roll(sample_rate, 0.85, 0.26, rng)
	if cue == "bag_roll":
		return _synth_rustle(sample_rate, 0.70, 0.28, rng, crisp=True)
	if cue == "door_scratch":
		return _synth_scratch_claws(sample_rate, 3, 0.22, rng)
	if cue == "high_jump_down":
		return _synth_impact(sample_rate, 140.0, 0.24, 0.32, rng)
	if cue == "soft_rain":
		return _synth_rustle(sample_rate, 1.10, 0.12, rng, crisp=False)
	if cue == "fountain_water":
		return _synth_lapping(sample_rate, 6, 0.18, rng)
	if cue == "wand_swish":
		swish = _synth_rustle(sample_rate, 0.22, 0.22, rng, crisp=True)
		bell = _synth_bell(sample_rate, 0.15)
		length = min(len(swish), len(bell))
		return [swish[i] + bell[i] for i in range(length)]
	if cue == "tug_growl":
		return _synth_purr(sample_rate, 0.55, 0.34)
	if cue == "pomodoro_chime":
		return _synth_chime(sample_rate, 0.28)
	if cue == "trill_greet":
		return _synth_trill(sample_rate, 0.34, 0.30)
	if cue == "nose_boop":
		sniff = _synth_rustle(sample_rate, 0.14, 0.16, rng, crisp=False)
		purr = _synth_purr(sample_rate, 0.42, 0.20)
		return sniff + purr
	if cue == "clumsy_slip":
		slip = _synth_steps(sample_rate, 4, 0.045, 0.24, rng)
		thud = _synth_impact(sample_rate, 190.0, 0.16, 0.26, rng)
		return slip + thud
	if cue == "belly_flop":
		thump = _synth_impact(sample_rate, 130.0, 0.18, 0.24, rng)
		roll = _synth_rustle(sample_rate, 0.32, 0.16, rng, crisp=False)
		return thump + roll
	if cue == "wood_charm":
		return _synth_wood_charm(sample_rate, 0.24)
	if cue == "tuck_blanket":
		knead = _synth_steps(sample_rate, 2, 0.20, 0.14, rng)
		purr = _synth_purr(sample_rate, 0.85, 0.20)
		return knead + purr
	life_samples = _synthesize_life_cue_mono(cue, sample_rate, rng)
	if life_samples is not None:
		return life_samples
	return _synth_meow(sample_rate, 0.25, 440.0, 560.0, 480.0, 0.24)


def _synthesize_life_cue_mono(cue: str, sample_rate: int, rng: random.Random) -> Optional[List[float]]:
	"""為進階活體生活功能（22 項新體驗）即時合成對應音效，不影響既有 54 個錄音棚 .wav 資產清單。"""
	def _hairball() -> List[float]:
		# 模擬貓咪吐毛球「嘔、嘔、嘔」的節奏
		g1 = _synth_rustle(sample_rate, 0.16, 0.24, rng, crisp=True)
		gap = [0.0] * int(sample_rate * 0.10)
		g2 = _synth_rustle(sample_rate, 0.18, 0.28, rng, crisp=True)
		g3 = _synth_impact(sample_rate, 160.0, 0.18, 0.20, rng)
		return g1 + gap + g2 + gap + g3

	builders = {
		"litter_accident": lambda: _synth_rustle(sample_rate, 0.25, 0.14, rng, crisp=False) + _synth_lapping(sample_rate, 4, 0.18, rng),
		"hairball_cough": _hairball,
		"squish_step": lambda: _synth_impact(sample_rate, 120.0, 0.18, 0.24, rng),
		"alarm_meow_soft": lambda: _synth_meow(sample_rate, 0.34, 430.0, 560.0, 480.0, 0.22),
		"alarm_face_step": lambda: _synth_steps(sample_rate, 3, 0.16, 0.22, rng),
		"alarm_pat_head": lambda: _synth_steps(sample_rate, 5, 0.09, 0.26, rng),
		"alarm_urgent_meow": lambda: _synth_meow(sample_rate, 0.32, 540.0, 780.0, 520.0, 0.32) + ([0.0] * int(sample_rate * 0.08)) + _synth_meow(sample_rate, 0.36, 560.0, 820.0, 490.0, 0.34),
		"christmas_bell_roll": lambda: _synth_bell(sample_rate, 0.26) + _synth_ball_roll(sample_rate, 0.85, 0.24, rng),
		"firecracker_pop": lambda: _synth_impact(sample_rate, 260.0, 0.10, 0.28, rng) + _synth_impact(sample_rate, 320.0, 0.09, 0.24, rng) + _synth_rustle(sample_rate, 0.22, 0.22, rng, crisp=True),
		"ghost_growl": lambda: _synth_purr(sample_rate, 0.95, 0.30),
		"water_lap_cup": lambda: _synth_lapping(sample_rate, 6, 0.22, rng),
		"ear_twitch": lambda: _synth_rustle(sample_rate, 0.10, 0.14, rng, crisp=False),
		"startup_run_greet": lambda: _synth_steps(sample_rate, 5, 0.07, 0.26, rng) + _synth_trill(sample_rate, 0.28, 0.28),
		"shutdown_sit_bye": lambda: _synth_steps(sample_rate, 2, 0.12, 0.18, rng) + _synth_meow(sample_rate, 0.32, 420.0, 520.0, 380.0, 0.20),
		"duo_meow_duet": lambda: _synth_meow(sample_rate, 0.26, 480.0, 680.0, 520.0, 0.26) + _synth_meow(sample_rate, 0.28, 390.0, 560.0, 440.0, 0.24),
		"neighbor_standoff": lambda: _synth_purr(sample_rate, 0.65, 0.26) + _synth_meow(sample_rate, 0.35, 510.0, 740.0, 420.0, 0.26),
		"dream_mumble": lambda: _synth_meow(sample_rate, 0.22, 410.0, 480.0, 360.0, 0.16),
		"box_rustle": lambda: _synth_rustle(sample_rate, 0.62, 0.26, rng, crisp=True),
		"step_soft": lambda: _synth_steps(sample_rate, 3, 0.18, 0.16, rng),
	}
	builder = builders.get(cue)
	return builder() if builder is not None else None


def load_wav_mono(file_path: str, target_sample_rate: int = DEFAULT_SAMPLE_RATE) -> Optional[List[float]]:
	"""若使用者有放實體 .wav 音效檔，讀進來並轉成統一取樣率的單聲道浮點樣本。"""
	if not os.path.exists(file_path):
		return None
	try:
		with wave.open(file_path, "rb") as wf:
			channels = wf.getnchannels()
			sampwidth = wf.getsampwidth()
			src_rate = wf.getframerate()
			raw = wf.readframes(wf.getnframes())
		if sampwidth != 2 or channels <= 0:
			return None
		if audioop is not None:
			mono_bytes = raw
			if channels == 2:
				mono_bytes = audioop.tomono(mono_bytes, 2, 0.5, 0.5)
			elif channels > 2:
				pcm_multi = array.array("h")
				pcm_multi.frombytes(raw)
				mono_arr = array.array(
					"h",
					(int(sum(pcm_multi[i : i + channels]) / channels) for i in range(0, len(pcm_multi) - (channels - 1), channels)),
				)
				mono_bytes = mono_arr.tobytes()
			if src_rate != target_sample_rate and src_rate > 0:
				mono_bytes, _state = audioop.ratecv(mono_bytes, 2, 1, src_rate, target_sample_rate, None)
			pcm = array.array("h")
			pcm.frombytes(mono_bytes)
			return [sample / 32768.0 for sample in pcm]

		pcm = array.array("h")
		pcm.frombytes(raw)
		mono: List[float] = []
		if channels == 1:
			mono = [sample / 32768.0 for sample in pcm]
		else:
			for i in range(0, len(pcm) - (channels - 1), channels):
				avg = sum(pcm[i : i + channels]) / channels
				mono.append(avg / 32768.0)
		if src_rate != target_sample_rate and src_rate > 0:
			return _resample_with_jitter(mono, src_rate / float(target_sample_rate))
		return mono
	except Exception:
		return None


def mix_stereo_pcm(
	track_a: bytes,
	track_b: bytes,
	gain_a: float = 1.0,
	gain_b: float = 0.55,
) -> bytes:
	"""把兩段 16-bit 立體聲 PCM 依音量比例混音成單一立體聲流，並確保峰值絕不爆音削波。"""
	pcm_a = array.array("h")
	pcm_b = array.array("h")
	if track_a:
		pcm_a.frombytes(track_a)
	if track_b:
		pcm_b.frombytes(track_b)

	n = max(len(pcm_a), len(pcm_b))
	if n == 0:
		return b""

	mixed = [0.0] * n
	peak_abs = 0.0
	for i in range(n):
		val_a = float(pcm_a[i]) * gain_a if i < len(pcm_a) else 0.0
		val_b = float(pcm_b[i]) * gain_b if i < len(pcm_b) else 0.0
		combined = val_a + val_b
		mixed[i] = combined
		abs_val = abs(combined)
		if abs_val > peak_abs:
			peak_abs = abs_val

	limit = MAX_SAFE_PEAK * 32767.0
	scale = min(1.0, limit / peak_abs) if peak_abs > limit and peak_abs > 0.0 else 1.0
	out = array.array("h", [0] * n)
	for i, sample in enumerate(mixed):
		clamped = max(-32767.0, min(32767.0, sample * scale))
		out[i] = int(clamped)
	return out.tobytes()


@dataclass
class _AudioJob:
	"""排進背景音效佇列的單筆播放任務，支援移動軌跡、房間空間聲學與軌道音量倍率。"""

	cue: str
	position: RoomPosition
	voice_pitch: float
	end_position: Optional[RoomPosition] = None
	acoustic_env: str = "intimate"
	gain_scale: float = 1.0


def get_recommended_wav_cues() -> Tuple[str, ...]:
	"""回傳最常聽到的核心 .wav 檔名清單，方便玩家自備真實貓咪錄音放進資料夾覆蓋。"""
	return (
		"meow_happy",
		"meow_curious",
		"meow_lazy",
		"meow_complain",
		"trill_greet",
		"purr_soft",
		"purr_loud",
		"nuzzle_purr",
		"hiss_nip",
		"eat_crunch",
		"drink_lap",
		"chirp_ekekek",
		"welcome_home",
		"stretch_yawn",
		"sleepy_sigh",
		"paw_lick",
		"paw_steps",
		"paw_dash",
		"zoomies_run",
		"tail_thump",
		"belly_flop",
		"tuck_blanket",
		"wood_charm",
	)


# 保護 nvwave.WavePlayer 建構流程：避免雙音軌執行緒同時初始化時觸發底層 WASAPI 全域狀態競爭
_NVWAVE_INIT_LOCK = threading.Lock()


def _com_init_mta() -> bool:
	"""在 Windows 背景執行緒啟動時初始化 COM（MTA 模式），避免 WASAPI 與 Shell API 跨執行緒崩潰。"""
	if sys.platform != "win32":
		return False
	try:
		ole32 = ctypes.windll.ole32
		ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
		ole32.CoInitializeEx.restype = ctypes.c_long
		# COINIT_MULTITHREADED = 0x0；回傳 S_OK(0) 或 S_FALSE(1) 代表這個執行緒稍後需要配對呼叫 CoUninitialize
		hr = int(ole32.CoInitializeEx(None, 0))
		return hr in (0, 1)
	except Exception:
		return False


def _com_uninit(initialized: bool) -> None:
	"""若背景執行緒曾經成功初始化 COM，結束前配對釋放 COM 資源。"""
	if not initialized or sys.platform != "win32":
		return
	try:
		ctypes.windll.ole32.CoUninitialize()
	except Exception:
		pass


def get_available_output_devices() -> List[Tuple[str, str]]:
	"""列舉目前系統可用的音訊輸出裝置，第一項固定為跟隨 NVDA 預設輸出裝置。"""
	devices: List[Tuple[str, str]] = [("", _("跟隨 NVDA 預設輸出裝置"))]
	try:
		from utils import mmdevice
		for dev in mmdevice.getOutputDevices(includeDefault=False):
			dev_id = str(getattr(dev, "id", "") or "").strip()
			dev_name = str(getattr(dev, "friendlyName", "") or "").strip()
			if dev_id and dev_name:
				devices.append((dev_id, dev_name))
	except Exception:
		pass
	return devices


class _NvwavePlaybackSink:
	"""封裝 NVDA 內建 nvwave.WavePlayer 的真實播放輸出介面。"""

	def __init__(self, sample_rate: int, output_device: str = ""):
		import nvwave
		# 在鎖內串行建構 WavePlayer，優先使用玩家指定的獨立輸出裝置，否則跟隨 NVDA 設定
		with _NVWAVE_INIT_LOCK:
			selected_device = (output_device or "").strip()
			if not selected_device:
				selected_device = nvwave.WavePlayer.DEFAULT_DEVICE_KEY
				try:
					import config
					selected_device = config.conf["audio"]["outputDevice"]
				except Exception:
					pass
			self._player = nvwave.WavePlayer(
				channels=2,
				samplesPerSec=sample_rate,
				bitsPerSample=16,
				outputDevice=selected_device,
				wantDucking=False,  # 絕對不讓貓咪音效去壓低使用者正在聽的影片或音樂
				purpose=nvwave.AudioPurpose.SOUNDS,
			)

	def play(self, stereo_pcm: bytes) -> None:
		"""把立體聲 PCM 位元組送給音效卡播放，播完立刻同步並停流以防緩衝區重複循環。"""
		if not stereo_pcm:
			return
		self._player.feed(stereo_pcm)
		# 等待本段音效完整播畢並停掉 WASAPI 串流，同時清掉 _lastActiveTime 避開主執行緒 _idleCheck 競爭
		try:
			self._player.idle()
		except Exception:
			pass
		try:
			self._player.stop()
		except Exception:
			pass

	def stop(self) -> None:
		"""立刻停止目前播放中的音效。"""
		try:
			self._player.stop()
		except Exception:
			pass

	def close(self) -> None:
		"""關閉音效裝置並釋放資源。"""
		try:
			self._player.close()
		except Exception:
			pass


class AudioEngine:
	"""管理 3D 房間空間化、音量正規化、語音避讓與背景非同步播放的音效引擎。"""

	def __init__(
		self,
		sounds_dir: Optional[str] = None,
		sample_rate: int = DEFAULT_SAMPLE_RATE,
		playback_sink: Optional[object] = None,
		rng: Optional[random.Random] = None,
		clock: Optional[Callable[[], float]] = None,
		enable_worker: bool = True,
		ambient_playback_sink: Optional[object] = None,
		passive_vocal_cooldown_sec: float = 25.0,
		output_device: str = "",
		event_logger: Optional[object] = None,
	):
		self.sounds_dir = sounds_dir or os.path.join(os.path.dirname(__file__), "sounds")
		self.custom_sounds_dir: str = ""
		self.sample_rate = sample_rate
		self.rng = rng or random.Random()
		self.clock = clock or time.monotonic

		self._master_volume: float = 0.85
		self._ducking_ratio: float = 0.25
		self._room_scale: float = 0.72
		self._speech_duck_until: float = 0.0
		self._passive_vocal_cooldown_sec: float = _clamp_float(float(passive_vocal_cooldown_sec), 0.0, 300.0)
		self._last_vocal_play_ts: float = -9999.0
		self._output_device: str = (output_device or "").strip()
		self._sink_recreate_needed: bool = False
		self._ambient_sink_recreate_needed: bool = False
		self._event_logger = event_logger
		self._wav_cache: Dict[str, List[float]] = {}
		self._wav_variants_cache: Dict[str, List[List[float]]] = {}
		self._last_variant_idx: Dict[str, int] = {}
		# 波形快取與 16-bit PCM 快取：省去重複浮點轉檔與重採樣成本
		self._synth_cache: Dict[str, List[float]] = {}
		self._pcm16_variants_cache: Dict[str, List[bytes]] = {}
		self._pcm16_synth_cache: Dict[str, bytes] = {}
		self._render_cache: Dict[Tuple[object, ...], bytes] = {}

		# 保護共用波形快取、隨機數產生器與雙軌音效輸出裝置的執行緒安全鎖
		self._render_lock = threading.RLock()
		self._sink_lock = threading.RLock()

		# 主事件軌（貓咪叫聲、腳步、推杯子等即時動作）
		self._sink = playback_sink
		self._sink_initialized = playback_sink is not None
		self._owns_sink = playback_sink is None
		self._queue: queue.Queue[Optional[_AudioJob]] = queue.Queue(maxsize=16)

		# 環境底噪軌（窗外雨聲、持續呼嚕、電腦散熱口暖風），獨立於事件軌並行混音不排隊
		self._ambient_sink = ambient_playback_sink
		self._ambient_sink_initialized = ambient_playback_sink is not None
		self._owns_ambient_sink = ambient_playback_sink is None
		self._ambient_queue: queue.Queue[Optional[_AudioJob]] = queue.Queue(maxsize=4)
		self._last_ambient_cue: str = ""
		self._last_ambient_ts: float = -9999.0

		self._stop_event = threading.Event()
		self._worker: Optional[threading.Thread] = None
		self._ambient_worker: Optional[threading.Thread] = None

		if enable_worker:
			self._worker = threading.Thread(
				target=self._worker_loop,
				name="nvdaCat-AudioWorker",
				daemon=True,
			)
			self._worker.start()
			self._ambient_worker = threading.Thread(
				target=self._ambient_worker_loop,
				name="nvdaCat-AmbientAudioWorker",
				daemon=True,
			)
			self._ambient_worker.start()

	def set_event_logger(self, event_logger: Optional[object]) -> None:
		"""綁定電子貓專屬事件紀錄器，讓每筆播音、抑制與底層錯誤都留下記錄。"""
		self._event_logger = event_logger

	def _record_event(self, category: str, event: str, summary: str, **fields: object) -> None:
		"""安全將音訊引擎事件寫入專屬紀錄器；未綁定或發生例外時不影響播音。"""
		logger = self._event_logger
		if logger is None:
			return
		try:
			logger.log(category, event, summary, **fields)  # type: ignore[attr-defined]
		except Exception:
			pass

	def set_volume(self, volume: float) -> None:
		"""設定貓咪總音量（0.0 到 1.0）。"""
		self._master_volume = _clamp_float(volume, 0.0, 1.0)

	def set_ducking_ratio(self, ratio: float) -> None:
		"""設定 NVDA 說話時貓咪音量要降到幾成（預設 0.25 即 25%）。"""
		self._ducking_ratio = _clamp_float(ratio, 0.1, 1.0)

	def set_passive_vocal_cooldown(self, seconds: float) -> None:
		"""動態調整背景被動叫聲之間的最短冷卻秒數（0 到 300 秒）。"""
		self._passive_vocal_cooldown_sec = _clamp_float(float(seconds), 0.0, 300.0)

	def get_output_device(self) -> str:
		"""取得目前指定的獨立音訊輸出裝置識別碼；空字串代表跟隨 NVDA 預設。"""
		return self._output_device

	def set_output_device(self, device_id: str) -> bool:
		"""切換貓咪雙軌音效的輸出裝置，並標記由各自背景播音執行緒安全重建裝置。"""
		clean = (device_id or "").strip()
		with self._sink_lock:
			if clean == self._output_device:
				return False
			self._output_device = clean
			if self._owns_sink:
				self._sink_recreate_needed = True
			if self._owns_ambient_sink:
				self._ambient_sink_recreate_needed = True
		self.stop_all()
		_debug_audio_log(f"output_device changed to {clean or 'NVDA_DEFAULT'}")
		self._record_event(
			"AUDIO",
			"output_device_changed",
			f"切換音效輸出裝置：{clean or '跟隨 NVDA 預設'}",
			device=clean or "NVDA_DEFAULT",
		)
		return True

	def set_room_scale(self, scale: float) -> None:
		"""依房間擴建大小調整 3D 早期反射空間尺度（0.6 到 1.5），並重置相關渲染快取。"""
		clamped = round(_clamp_float(scale, 0.6, 1.5), 2)
		if clamped != self._room_scale:
			self._room_scale = clamped
			with self._render_lock:
				self._render_cache.clear()

	def notify_speech_active(self, hold_seconds: float = 1.8) -> None:
		"""當 NVDA 準備講話時呼叫，把貓咪音量暫時壓低讓語音保持清楚。"""
		self._speech_duck_until = max(self._speech_duck_until, self.clock() + hold_seconds)

	def is_speech_ducked(self) -> bool:
		"""檢查現在是否正處於 NVDA 語音避讓期間。"""
		return self.clock() < self._speech_duck_until

	def set_custom_sounds_dir(self, path: str) -> None:
		"""即時切換自訂真實 .wav 音效包資料夾並清除舊快取，不用重開 NVDA 就能生效。"""
		clean = (path or "").strip()
		with self._render_lock:
			if clean != self.custom_sounds_dir:
				self.custom_sounds_dir = clean
				self._wav_cache.clear()
				self._wav_variants_cache.clear()
				self._last_variant_idx.clear()
				self._pcm16_variants_cache.clear()
				self._render_cache.clear()

	def _get_base_mono(self, cue: str, allow_variant: bool = True) -> List[float]:
		"""取得指定音效的單聲道基礎波形（支援 _2.._6 多變體不連續輪播，其次才回退合成音）。"""
		with self._render_lock:
			variants = self._wav_variants_cache.get(cue)
			if variants is None:
				search_dirs = [d for d in (self.custom_sounds_dir, self.sounds_dir) if d]
				for folder in search_dirs:
					found: List[List[float]] = []
					primary = load_wav_mono(os.path.join(folder, f"{cue}.wav"), target_sample_rate=self.sample_rate)
					if primary is not None:
						found.append(primary)
					for idx in range(2, 7):
						alt = load_wav_mono(os.path.join(folder, f"{cue}_{idx}.wav"), target_sample_rate=self.sample_rate)
						if alt is not None:
							found.append(alt)
					if found:
						variants = found
						self._wav_variants_cache[cue] = variants
						self._wav_cache[cue] = variants[0]
						break

			if variants:
				if not allow_variant or len(variants) == 1:
					return variants[0]
				last_idx = self._last_variant_idx.get(cue)
				candidates = [i for i in range(len(variants)) if i != last_idx]
				chosen_idx = self.rng.choice(candidates)
				self._last_variant_idx[cue] = chosen_idx
				return variants[chosen_idx]

			if cue not in self._synth_cache:
				self._synth_cache[cue] = _synthesize_cue_mono(cue, self.sample_rate, self.rng)
			return self._synth_cache[cue]

	def _get_base_pcm16(self, cue: str, allow_variant: bool = True) -> bytes:
		"""取得快取的單聲道 16-bit PCM 位元組，同時完全沿用多變體不連續輪播邏輯。"""
		with self._render_lock:
			base_mono = self._get_base_mono(cue, allow_variant=allow_variant)
			variants = self._wav_variants_cache.get(cue)
			if variants:
				pcm_list = self._pcm16_variants_cache.get(cue)
				if pcm_list is None or len(pcm_list) != len(variants):
					pcm_list = [_mono_floats_to_pcm16(v) for v in variants]
					self._pcm16_variants_cache[cue] = pcm_list
				idx = 0 if (not allow_variant or len(variants) == 1) else self._last_variant_idx.get(cue, 0)
				if 0 <= idx < len(pcm_list):
					return pcm_list[idx]

			cached_synth = self._pcm16_synth_cache.get(cue)
			if cached_synth is None:
				cached_synth = _mono_floats_to_pcm16(base_mono)
				self._pcm16_synth_cache[cue] = cached_synth
			return cached_synth

	def _prepare_pitched_mono(self, cue: str, voice_pitch: float, apply_jitter: bool) -> List[float]:
		"""取得單聲道音訊並套用隨機 ±5% 音高與多變體輪播，消除重複聽的機械感。"""
		with self._render_lock:
			base = self._get_base_mono(cue, allow_variant=apply_jitter)
			jitter = self.rng.uniform(0.95, 1.05) if apply_jitter else 1.0
		vocal_cues = ("meow", "purr", "nuzzle", "welcome", "stretch", "trill")
		pitch = voice_pitch * jitter if cue.startswith(vocal_cues) else jitter
		return _resample_with_jitter(base, pitch)

	def _prepare_pitched_pcm16(self, cue: str, voice_pitch: float, apply_jitter: bool) -> bytes:
		"""利用 C 層級 audioop.ratecv 完成音高與速度微調，大幅縮短 CPU 佔用時間。"""
		with self._render_lock:
			base_pcm = self._get_base_pcm16(cue, allow_variant=apply_jitter)
			if audioop is None or not base_pcm:
				return base_pcm
			jitter = self.rng.uniform(0.95, 1.05) if apply_jitter else 1.0
		vocal_cues = ("meow", "purr", "nuzzle", "welcome", "stretch", "trill")
		pitch = voice_pitch * jitter if cue.startswith(vocal_cues) else jitter
		if abs(pitch - 1.0) <= 0.004:
			return base_pcm
		in_rate = max(4000, int(round(self.sample_rate * pitch)))
		resampled, _state = audioop.ratecv(base_pcm, 2, 1, in_rate, self.sample_rate, None)
		return resampled

	def _spatial_gains(self, x: float, y: float) -> Tuple[float, float, float, int, int]:
		"""依房間位置算出距離衰減、左右耳音量比例與左右耳時間差取樣數。"""
		cx = _clamp_float(x, -3.0, 3.0)
		cy = _clamp_float(y, -3.0, 3.0)
		dist = math.hypot(cx, cy)
		distance_gain = 1.0 / (1.0 + 0.45 * dist)
		pan = _clamp_float(cx / 2.6, -1.0, 1.0)
		angle = (pan + 1.0) * (math.pi * 0.25)
		left_gain = math.cos(angle)
		right_gain = math.sin(angle)
		delay_samples = int(round(abs(pan) * 0.00065 * self.sample_rate))
		left_delay = delay_samples if pan > 0 else 0
		right_delay = delay_samples if pan < 0 else 0
		return distance_gain, left_gain, right_gain, left_delay, right_delay

	def _compute_base_scale(
		self,
		raw_peak: float,
		ducked: bool,
		gain_scale: float,
		acoustic_env: str,
	) -> float:
		"""統一計算安全峰值正規化、語音避讓、音量比例與隔門衰減後的基礎增益。"""
		norm_scale = min(1.0, MAX_SAFE_PEAK / raw_peak) if raw_peak > 0 else 1.0
		duck_mult = self._ducking_ratio if ducked else 1.0
		safe_gain = _clamp_float(gain_scale, 0.0, 1.5)
		door_atten = 0.42 if acoustic_env == "behind_door" else 1.0
		return norm_scale * self._master_volume * duck_mult * safe_gain * door_atten

	def _store_render_cache(self, cache_key: Optional[Tuple[object, ...]], stereo_bytes: bytes) -> None:
		"""寫入立體聲渲染快取並於達上限時淘汰一半舊項目，避免重複實作。"""
		if cache_key is None:
			return
		with self._render_lock:
			if len(self._render_cache) >= 64:
				for k in list(self._render_cache.keys())[:32]:
					self._render_cache.pop(k, None)
			self._render_cache[cache_key] = stereo_bytes

	def render_stereo_pcm(
		self,
		cue: str,
		position: RoomPosition,
		voice_pitch: float = 1.0,
		apply_jitter: bool = True,
		acoustic_env: str = "intimate",
		gain_scale: float = 1.0,
	) -> bytes:
		"""把單聲道音效算成帶有全房間 3D 位置感與紙箱／房間／隔門空間聲學的 16-bit 立體聲 PCM。"""
		x = _clamp_float(position.x, -3.0, 3.0)
		y = _clamp_float(position.y, -3.0, 3.0)
		ducked = self.is_speech_ducked()
		cache_key: Optional[Tuple[object, ...]] = None
		if not apply_jitter:
			cache_key = (
				cue,
				round(x, 2),
				round(y, 2),
				round(voice_pitch, 3),
				acoustic_env,
				round(self._room_scale, 2),
				round(gain_scale, 3),
				round(self._master_volume, 3),
				ducked,
			)
			with self._render_lock:
				cached_pcm = self._render_cache.get(cache_key)
			if cached_pcm is not None:
				return cached_pcm

		if audioop is not None:
			pcm = self._prepare_pitched_pcm16(cue, voice_pitch, apply_jitter)
			if not pcm:
				return b""
			pcm = _pcm16_apply_acoustics(pcm, acoustic_env, self.sample_rate, room_scale=self._room_scale)
			dist = math.hypot(x, y)
			if y < -0.2 or dist > 1.8:
				passes = 2 if (y < -0.8 or dist > 2.2) else 1
				pcm = _pcm16_lowpass(pcm, passes=passes)

			distance_gain, left_gain, right_gain, left_delay, right_delay = self._spatial_gains(x, y)
			raw_peak = audioop.max(pcm, 2) / 32767.0
			total_scale = distance_gain * self._compute_base_scale(raw_peak, ducked, gain_scale, acoustic_env)

			l_scale = min(0.98, total_scale * left_gain)
			r_scale = min(0.98, total_scale * right_gain)
			if left_delay == 0 and right_delay == 0:
				stereo_bytes = audioop.tostereo(pcm, 2, l_scale, r_scale)
			else:
				max_delay = max(left_delay, right_delay)
				pad_total_b = (len(pcm) // 2 + max_delay) * 2
				l_pad = (b"\x00" * (left_delay * 2)) + pcm + (b"\x00" * ((max_delay - left_delay) * 2))
				r_pad = (b"\x00" * (right_delay * 2)) + pcm + (b"\x00" * ((max_delay - right_delay) * 2))
				left_st = audioop.tostereo(l_pad[:pad_total_b], 2, l_scale, 0.0)
				right_st = audioop.tostereo(r_pad[:pad_total_b], 2, 0.0, r_scale)
				stereo_bytes = audioop.add(left_st, right_st, 2)

			self._store_render_cache(cache_key, stereo_bytes)
			return stereo_bytes

		pitched = self._prepare_pitched_mono(cue, voice_pitch, apply_jitter)
		pitched = _apply_room_acoustics(pitched, acoustic_env, self.sample_rate, room_scale=self._room_scale)
		dist = math.hypot(x, y)

		# 貓咪在身後或距離很遠時，稍微濾掉高頻讓空間感更像真實房間
		if y < -0.2 or dist > 1.8:
			muffle_alpha = _clamp_float(0.65 - (0.12 * dist) - (0.15 if y < 0 else 0.0), 0.22, 0.85)
			pitched = _lowpass_muffle(pitched, muffle_alpha)

		distance_gain, left_gain, right_gain, left_delay, right_delay = self._spatial_gains(x, y)
		max_delay = max(left_delay, right_delay)

		# 峰值安全正規化：確保加上殘響後最大振幅依然不超過安全上限 MAX_SAFE_PEAK
		raw_peak = max((abs(s) for s in pitched), default=0.0)
		total_scale = distance_gain * self._compute_base_scale(raw_peak, ducked, gain_scale, acoustic_env)

		total_frames = len(pitched) + max_delay
		stereo = array.array("h", [0] * (total_frames * 2))
		for i, sample in enumerate(pitched):
			scaled = sample * total_scale
			l_idx = (i + left_delay) * 2
			r_idx = (i + right_delay) * 2 + 1
			stereo[l_idx] = int(_clamp_float(scaled * left_gain, -0.98, 0.98) * 32767.0)
			stereo[r_idx] = int(_clamp_float(scaled * right_gain, -0.98, 0.98) * 32767.0)
		stereo_bytes = stereo.tobytes()
		self._store_render_cache(cache_key, stereo_bytes)
		return stereo_bytes

	def render_moving_stereo_pcm(
		self,
		cue: str,
		start_pos: RoomPosition,
		end_pos: RoomPosition,
		voice_pitch: float = 1.0,
		apply_jitter: bool = True,
		acoustic_env: str = "intimate",
		gain_scale: float = 1.0,
	) -> bytes:
		"""讓音效從房間起點平滑移動到終點，同時保留空間聲學質感。"""
		ducked = self.is_speech_ducked()
		if audioop is not None:
			pcm = self._prepare_pitched_pcm16(cue, voice_pitch, apply_jitter)
			if not pcm:
				return b""
			pcm = _pcm16_apply_acoustics(pcm, acoustic_env, self.sample_rate, room_scale=self._room_scale)
			raw_peak = audioop.max(pcm, 2) / 32767.0
			base_scale = self._compute_base_scale(raw_peak, ducked, gain_scale, acoustic_env)

			total_bytes = len(pcm)
			if total_bytes < 2:
				return b""
			chunk_bytes = 1024  # 每次處理 512 個取樣點，兼顧平滑空間軌跡與 C 加速效能
			denom = max(1, total_bytes - 2)
			chunks: List[bytes] = []
			for start_b in range(0, total_bytes, chunk_bytes):
				progress = start_b / denom
				cur_x = start_pos.x + (end_pos.x - start_pos.x) * progress
				cur_y = start_pos.y + (end_pos.y - start_pos.y) * progress
				distance_gain, left_gain, right_gain, _, _ = self._spatial_gains(cur_x, cur_y)
				scale = base_scale * distance_gain
				l_scale = min(0.98, scale * left_gain)
				r_scale = min(0.98, scale * right_gain)
				chunks.append(audioop.tostereo(pcm[start_b : start_b + chunk_bytes], 2, l_scale, r_scale))
			return b"".join(chunks)

		pitched = self._prepare_pitched_mono(cue, voice_pitch, apply_jitter)
		pitched = _apply_room_acoustics(pitched, acoustic_env, self.sample_rate, room_scale=self._room_scale)
		raw_peak = max((abs(s) for s in pitched), default=0.0)
		base_scale = self._compute_base_scale(raw_peak, ducked, gain_scale, acoustic_env)

		n = len(pitched)
		stereo = array.array("h", [0] * (n * 2))
		if n == 0:
			return stereo.tobytes()

		chunk_size = 256
		last_denom = max(1, n - 1)
		for start_idx in range(0, n, chunk_size):
			progress = start_idx / last_denom
			cur_x = start_pos.x + (end_pos.x - start_pos.x) * progress
			cur_y = start_pos.y + (end_pos.y - start_pos.y) * progress
			distance_gain, left_gain, right_gain, _, _ = self._spatial_gains(cur_x, cur_y)
			scale = base_scale * distance_gain
			end_idx = min(n, start_idx + chunk_size)
			for i in range(start_idx, end_idx):
				scaled = pitched[i] * scale
				stereo[i * 2] = int(_clamp_float(scaled * left_gain, -0.98, 0.98) * 32767.0)
				stereo[i * 2 + 1] = int(_clamp_float(scaled * right_gain, -0.98, 0.98) * 32767.0)
		return stereo.tobytes()

	def _ensure_sink(self) -> Optional[object]:
		"""延後到背景執行緒真正需要播音時才建立主事件軌音效裝置；切換輸出裝置時也在本執行緒安全重建。"""
		with self._sink_lock:
			if self._sink_recreate_needed and self._owns_sink:
				old_sink = self._sink
				self._sink = None
				self._sink_initialized = False
				self._sink_recreate_needed = False
				if old_sink is not None:
					try:
						old_sink.close()  # type: ignore[attr-defined]
					except Exception:
						pass
			if self._sink_initialized:
				return self._sink
			self._sink_initialized = True
			target_device = self._output_device
			try:
				self._sink = _NvwavePlaybackSink(self.sample_rate, output_device=target_device)
			except Exception as err:
				self._sink = None
				self._record_event("ERROR", "sink_init_error", f"主事件音軌初始化失敗：{err}", device=target_device or "NVDA_DEFAULT")
			return self._sink

	def _ensure_ambient_sink(self) -> Optional[object]:
		"""延後建立第二條環境底噪軌音效裝置，並在更換輸出裝置時於本執行緒安全重建。"""
		with self._sink_lock:
			if self._ambient_sink_recreate_needed and self._owns_ambient_sink:
				old_sink = self._ambient_sink
				self._ambient_sink = None
				self._ambient_sink_initialized = False
				self._ambient_sink_recreate_needed = False
				if old_sink is not None:
					try:
						old_sink.close()  # type: ignore[attr-defined]
					except Exception:
						pass
			if self._ambient_sink_initialized:
				return self._ambient_sink
			self._ambient_sink_initialized = True
			target_device = self._output_device
			try:
				self._ambient_sink = _NvwavePlaybackSink(self.sample_rate, output_device=target_device)
			except Exception as err:
				self._ambient_sink = None
				self._record_event("ERROR", "ambient_sink_init_error", f"環境底噪音軌初始化失敗：{err}", device=target_device or "NVDA_DEFAULT")
			return self._ambient_sink

	def _play_job_on_sink(self, sink: object, job: _AudioJob) -> None:
		"""把單筆音效任務渲染成 3D 立體聲 PCM 並送到指定的輸出裝置播放。"""
		if job.end_position is not None:
			pcm = self.render_moving_stereo_pcm(
				job.cue,
				job.position,
				job.end_position,
				voice_pitch=job.voice_pitch,
				acoustic_env=job.acoustic_env,
				gain_scale=job.gain_scale,
			)
		else:
			pcm = self.render_stereo_pcm(
				job.cue,
				job.position,
				voice_pitch=job.voice_pitch,
				acoustic_env=job.acoustic_env,
				gain_scale=job.gain_scale,
			)
		sink.play(pcm)  # type: ignore[attr-defined]

	def _worker_loop(self) -> None:
		"""背景主事件軌播音執行緒，依序把排隊的貓咪動作音效送去播放並在同執行緒釋放裝置。"""
		com_init = _com_init_mta()
		try:
			while not self._stop_event.is_set():
				try:
					job = self._queue.get(timeout=0.3)
				except queue.Empty:
					continue
				if job is None or self._stop_event.is_set():
					break
				sink = self._ensure_sink()
				if sink is None:
					continue
				try:
					self._play_job_on_sink(sink, job)
				except Exception as err:
					self._record_event("ERROR", "playback_error", f"主音軌播放失敗：{err}", cue=job.cue)
				time.sleep(0)  # 主動禮讓 Python GIL，確保不跟主執行緒搶鍵盤響應
		finally:
			if self._owns_sink:
				with self._sink_lock:
					sink_to_close = self._sink
					self._sink = None
				if sink_to_close is not None:
					try:
						sink_to_close.close()  # type: ignore[attr-defined]
					except Exception:
						pass
			_com_uninit(com_init)

	def _ambient_worker_loop(self) -> None:
		"""背景環境底噪軌執行緒，專責播放窗外雨聲、持續呼嚕等底景聲，並在同執行緒釋放裝置。"""
		com_init = _com_init_mta()
		try:
			while not self._stop_event.is_set():
				try:
					job = self._ambient_queue.get(timeout=0.3)
				except queue.Empty:
					continue
				if job is None or self._stop_event.is_set():
					break
				sink = self._ensure_ambient_sink()
				if sink is None:
					continue
				try:
					self._play_job_on_sink(sink, job)
				except Exception as err:
					self._record_event("ERROR", "ambient_playback_error", f"環境音軌播放失敗：{err}", cue=job.cue)
				time.sleep(0)
		finally:
			if self._owns_ambient_sink:
				with self._sink_lock:
					sink_to_close = self._ambient_sink
					self._ambient_sink = None
				if sink_to_close is not None:
					try:
						sink_to_close.close()  # type: ignore[attr-defined]
					except Exception:
						pass
			_com_uninit(com_init)

	def play(
		self,
		cue: str,
		position: Tuple[float, float] | RoomPosition = (0.0, 0.6),
		voice_pitch: float = 1.0,
		urgent: bool = False,
		acoustic_env: str = "intimate",
		gain_scale: float = 1.0,
		passive: bool = False,
		source: str = "",
	) -> bool:
		"""把定點音效排進背景播放佇列；若是緊急音效會先清空舊排隊，被動叫聲則套用全域冷卻。"""
		if cue in PASSIVE_VOCAL_CUES:
			now = self.clock()
			elapsed = now - self._last_vocal_play_ts
			if passive and not urgent and self._passive_vocal_cooldown_sec > 0.0 and elapsed < self._passive_vocal_cooldown_sec:
				rem = self._passive_vocal_cooldown_sec - elapsed
				_debug_audio_log(
					f"suppressed passive vocal cue={cue} source={source or 'unknown'} "
					f"cooldown_rem={rem:.1f}s"
				)
				self._record_event(
					"AUDIO",
					"play_suppressed",
					f"已抑制被動叫聲 {cue}（冷卻中）",
					cue=cue,
					source=source or "unknown",
					cooldown_rem=rem,
				)
				return False
			self._last_vocal_play_ts = now
		pos = position if isinstance(position, RoomPosition) else RoomPosition(position[0], position[1])
		if urgent:
			self._drain_queue()
		job = _AudioJob(
			cue=cue,
			position=pos,
			voice_pitch=voice_pitch,
			acoustic_env=acoustic_env,
			gain_scale=gain_scale,
		)
		try:
			self._queue.put_nowait(job)
			_debug_audio_log(
				f"play cue={cue} pos=({pos.x:.2f},{pos.y:.2f}) env={acoustic_env} "
				f"passive={passive} urgent={urgent} source={source or 'unknown'}"
			)
			self._record_event(
				"AUDIO",
				"play",
				f"播放音效 {cue}",
				cue=cue,
				pos=(pos.x, pos.y),
				env=acoustic_env,
				passive=passive,
				urgent=urgent,
				ducked=self.is_speech_ducked(),
				source=source or "unknown",
			)
			return True
		except queue.Full:
			self._record_event("AUDIO", "queue_full", f"主音軌佇列已滿，略過 {cue}", cue=cue, source=source or "unknown")
			return False

	def play_moving(
		self,
		cue: str,
		start_position: Tuple[float, float] | RoomPosition,
		end_position: Tuple[float, float] | RoomPosition,
		voice_pitch: float = 1.0,
		urgent: bool = False,
		acoustic_env: str = "intimate",
		gain_scale: float = 1.0,
		source: str = "",
	) -> bool:
		"""把會移動的 3D 音效排進播放佇列，聽出貓咪從起點跑到終點的空間軌跡。"""
		start_pos = (
			start_position
			if isinstance(start_position, RoomPosition)
			else RoomPosition(start_position[0], start_position[1])
		)
		end_pos = (
			end_position
			if isinstance(end_position, RoomPosition)
			else RoomPosition(end_position[0], end_position[1])
		)
		if urgent:
			self._drain_queue()
		job = _AudioJob(
			cue=cue,
			position=start_pos,
			end_position=end_pos,
			voice_pitch=voice_pitch,
			acoustic_env=acoustic_env,
			gain_scale=gain_scale,
		)
		try:
			self._queue.put_nowait(job)
			_debug_audio_log(
				f"play_moving cue={cue} from=({start_pos.x:.2f},{start_pos.y:.2f}) "
				f"to=({end_pos.x:.2f},{end_pos.y:.2f}) env={acoustic_env} source={source or 'unknown'}"
			)
			self._record_event(
				"AUDIO",
				"play_moving",
				f"播放移動音效 {cue}",
				cue=cue,
				from_pos=(start_pos.x, start_pos.y),
				to_pos=(end_pos.x, end_pos.y),
				env=acoustic_env,
				source=source or "unknown",
			)
			return True
		except queue.Full:
			self._record_event("AUDIO", "queue_full", f"主音軌佇列已滿，略過移動音 {cue}", cue=cue, source=source or "unknown")
			return False

	def play_ambient_bed(
		self,
		cue: str,
		position: Tuple[float, float] | RoomPosition = (0.3, 2.0),
		voice_pitch: float = 1.0,
		acoustic_env: str = "room_reverb",
		gain_scale: float = 0.45,
		source: str = "",
	) -> bool:
		"""將環境底噪（例如雨聲、散熱風、伴讀輕呼嚕）送入獨立第二音軌與貓咪動作同步混音。"""
		now = self.clock()
		# 1.5 秒內重複觸發同一種底噪時直接略過，並清空舊排隊只保留最新 1 筆避免連播吵雜
		if cue == self._last_ambient_cue and (now - self._last_ambient_ts) < 1.5:
			self._record_event("AUDIO", "ambient_dedup", f"略過重複環境音 {cue}", cue=cue, source=source or "unknown")
			return False
		self._last_ambient_cue = cue
		self._last_ambient_ts = now
		pos = position if isinstance(position, RoomPosition) else RoomPosition(position[0], position[1])
		job = _AudioJob(
			cue=cue,
			position=pos,
			voice_pitch=voice_pitch,
			acoustic_env=acoustic_env,
			gain_scale=gain_scale,
		)
		self._drain_ambient_queue()
		try:
			self._ambient_queue.put_nowait(job)
			_debug_audio_log(
				f"play_ambient cue={cue} pos=({pos.x:.2f},{pos.y:.2f}) "
				f"env={acoustic_env} source={source or 'unknown'}"
			)
			self._record_event(
				"AUDIO",
				"play_ambient",
				f"播放環境音 {cue}",
				cue=cue,
				pos=(pos.x, pos.y),
				env=acoustic_env,
				gain=gain_scale,
				source=source or "unknown",
			)
			return True
		except queue.Full:
			self._record_event("AUDIO", "ambient_queue_full", f"環境音軌佇列已滿，略過 {cue}", cue=cue)
			return False

	def _drain_queue(self) -> None:
		"""清空尚未播放的主事件排隊音效，讓緊急事件或停止命令立刻生效。"""
		while True:
			try:
				self._queue.get_nowait()
			except queue.Empty:
				break

	def _drain_ambient_queue(self) -> None:
		"""清空尚未播放的環境底噪排隊任務。"""
		while True:
			try:
				self._ambient_queue.get_nowait()
			except queue.Empty:
				break

	def stop_ambient(self) -> None:
		"""單獨停止環境底噪軌播放，不影響主事件軌。"""
		self._last_ambient_cue = ""
		self._last_ambient_ts = -9999.0
		self._drain_ambient_queue()
		with self._sink_lock:
			ambient_sink = self._ambient_sink
		if ambient_sink is not None:
			try:
				ambient_sink.stop()  # type: ignore[attr-defined]
			except Exception:
				pass
		self._record_event("AUDIO", "stop_ambient", "停止環境底噪軌")

	def stop_all(self) -> None:
		"""立刻停止所有音效並清空雙軌佇列。"""
		self._last_ambient_cue = ""
		self._last_ambient_ts = -9999.0
		self._drain_queue()
		self._drain_ambient_queue()
		with self._sink_lock:
			sink = self._sink
			ambient_sink = self._ambient_sink
		if sink is not None:
			try:
				sink.stop()  # type: ignore[attr-defined]
			except Exception:
				pass
		if ambient_sink is not None:
			try:
				ambient_sink.stop()  # type: ignore[attr-defined]
			except Exception:
				pass
		self._record_event("AUDIO", "stop_all", "停止全部音效軌道")

	def close(self) -> None:
		"""先停止所有正在播放的音效以喚醒工作執行緒，再安全等待結束並關閉剩餘音效裝置。"""
		self._stop_event.set()
		self.stop_all()
		try:
			self._queue.put_nowait(None)
		except queue.Full:
			pass
		try:
			self._ambient_queue.put_nowait(None)
		except queue.Full:
			pass
		if self._worker is not None and self._worker.is_alive():
			self._worker.join(timeout=2.0)
		if self._ambient_worker is not None and self._ambient_worker.is_alive():
			self._ambient_worker.join(timeout=2.0)
		if self._worker is None or not self._worker.is_alive():
			with self._sink_lock:
				sink = self._sink
				self._sink = None
			if sink is not None:
				try:
					sink.close()  # type: ignore[attr-defined]
				except Exception:
					pass
		if self._ambient_worker is None or not self._ambient_worker.is_alive():
			with self._sink_lock:
				ambient_sink = self._ambient_sink
				self._ambient_sink = None
			if ambient_sink is not None:
				try:
					ambient_sink.close()  # type: ignore[attr-defined]
				except Exception:
					pass
