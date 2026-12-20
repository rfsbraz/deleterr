# encoding: utf-8
"""Match titles by the file quality Radarr and Sonarr already keep.

Rules can protect a title (`exclude.quality`) or limit what a library may
delete (`quality`). Values come from each file's mediaInfo, with the Arr
quality definition as a fallback for resolution.
"""

from typing import Optional

# Common names people write, mapped to the height Radarr and Sonarr use.
RESOLUTION_ALIASES = {
    "8k": 4320,
    "4320": 4320,
    "4320p": 4320,
    "4k": 2160,
    "uhd": 2160,
    "2160": 2160,
    "2160p": 2160,
    "1440": 1440,
    "1440p": 1440,
    "1080": 1080,
    "1080p": 1080,
    "720": 720,
    "720p": 720,
    "576": 576,
    "576p": 576,
    "480": 480,
    "480p": 480,
    "sd": 480,
}

# Codec names Radarr, Sonarr and users mix for the same format.
CODEC_ALIASES = {
    "hevc": "hevc",
    "h265": "hevc",
    "h.265": "hevc",
    "x265": "hevc",
    "h264": "h264",
    "h.264": "h264",
    "x264": "h264",
    "avc": "h264",
    "av1": "av1",
    "vp9": "vp9",
    "vp8": "vp8",
    "mpeg2": "mpeg2",
    "mpeg2video": "mpeg2",
    "mpeg-2": "mpeg2",
    "vc1": "vc1",
    "vc-1": "vc1",
}


def quality_rules_active(rules) -> bool:
    """True when a quality block actually names a resolution, codec or bitrate."""
    if not isinstance(rules, dict):
        return False
    return bool(
        rules.get("resolutions")
        or rules.get("video_codecs")
        or rules.get("min_bitrate") is not None
        or rules.get("max_bitrate") is not None
    )


def library_quality_rules(library) -> tuple[Optional[dict], Optional[dict]]:
    """The exclusion rules and the deletion-limit rules for a library."""
    if not isinstance(library, dict):
        return None, None
    exclude = library.get("exclude") if isinstance(library.get("exclude"), dict) else {}
    exclude_rules = exclude.get("quality") if isinstance(exclude, dict) else None
    limit_rules = library.get("quality")
    return (
        exclude_rules if quality_rules_active(exclude_rules) else None,
        limit_rules if quality_rules_active(limit_rules) else None,
    )


def normalize_resolution(value) -> Optional[int]:
    """Turn a resolution label, pixel size or height into a comparable height."""
    if value is None or value is False:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        height = int(value)
        return _bucket_height(height) if height > 0 else None

    text = str(value).strip().lower().replace(" ", "")
    if not text:
        return None
    if text in RESOLUTION_ALIASES:
        return RESOLUTION_ALIASES[text]
    if "x" in text:
        parts = text.split("x")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            return _bucket_size(int(parts[0]), int(parts[1]))
    digits = "".join(ch for ch in text if ch.isdigit())
    if digits:
        height = int(digits)
        return _bucket_height(height) if height > 0 else None
    return None


def normalize_codec(value) -> Optional[str]:
    """Turn a codec name into a canonical token such as hevc or h264."""
    if value is None:
        return None
    text = str(value).strip().lower().replace(" ", "")
    if not text:
        return None
    return CODEC_ALIASES.get(text, text)


def parse_bitrate(value) -> Optional[int]:
    """Read Arr mediaInfo.videoBitrate (bits/s) and return kbps.

    Zero and unreadable values count as unknown. A string that already names
    kbps is kept in kbps so tests and docs can talk in the config unit.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return _bps_to_kbps(int(value))

    text = str(value).strip().lower()
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return None
    amount = int(digits)
    if "kbps" in text or "kb/s" in text:
        return amount if amount > 0 else None
    if "mbps" in text or "mb/s" in text:
        return amount * 1000 if amount > 0 else None
    return _bps_to_kbps(amount)


def file_quality(file_obj) -> dict:
    """Resolution height, codec and bitrate from one Radarr or Sonarr file."""
    if not isinstance(file_obj, dict):
        return {"resolution": None, "codec": None, "bitrate": None}

    media_info = file_obj.get("mediaInfo") if isinstance(file_obj.get("mediaInfo"), dict) else {}
    quality = file_obj.get("quality") if isinstance(file_obj.get("quality"), dict) else {}
    definition = quality.get("quality") if isinstance(quality.get("quality"), dict) else {}

    resolution = normalize_resolution(media_info.get("resolution"))
    if resolution is None:
        resolution = normalize_resolution(definition.get("resolution"))

    return {
        "resolution": resolution,
        "codec": normalize_codec(media_info.get("videoCodec")),
        "bitrate": parse_bitrate(media_info.get("videoBitrate")),
    }


def file_matches(quality: dict, rules: dict) -> Optional[bool]:
    """Whether one file matches every field the rules set.

    True or False when every needed field is known. None when a field the
    rules need is missing, so the caller can fail safe.
    """
    if not quality_rules_active(rules):
        return True

    resolutions = [normalize_resolution(item) for item in (rules.get("resolutions") or [])]
    resolutions = [item for item in resolutions if item is not None]
    if rules.get("resolutions"):
        if quality.get("resolution") is None:
            return None
        if quality["resolution"] not in resolutions:
            return False

    codecs = [normalize_codec(item) for item in (rules.get("video_codecs") or [])]
    codecs = [item for item in codecs if item]
    if rules.get("video_codecs"):
        if quality.get("codec") is None:
            return None
        if quality["codec"] not in codecs:
            return False

    min_bitrate = rules.get("min_bitrate")
    max_bitrate = rules.get("max_bitrate")
    if min_bitrate is not None or max_bitrate is not None:
        bitrate = quality.get("bitrate")
        if bitrate is None:
            return None
        if min_bitrate is not None and bitrate < min_bitrate:
            return False
        if max_bitrate is not None and bitrate > max_bitrate:
            return False

    return True


def any_file_matches(files, rules) -> Optional[bool]:
    """True if any file matches. None if a match cannot be ruled out."""
    unknown = False
    for file_obj in files:
        matched = file_matches(file_quality(file_obj), rules)
        if matched is True:
            return True
        if matched is None:
            unknown = True
    return None if unknown else False


def all_files_match(files, rules) -> Optional[bool]:
    """True if every file matches. None if a file cannot be classified."""
    if not files:
        return False
    unknown = False
    for file_obj in files:
        matched = file_matches(file_quality(file_obj), rules)
        if matched is False:
            return False
        if matched is None:
            unknown = True
    return None if unknown else True


def _bps_to_kbps(bits_per_second: int) -> Optional[int]:
    if bits_per_second <= 0:
        return None
    kbps = int(round(bits_per_second / 1000))
    return kbps if kbps > 0 else None


def _bucket_height(height: int) -> Optional[int]:
    """Group a pixel height with the usual 480p/720p/1080p/2160p/4320p class."""
    return _bucket_size(0, height)


def _bucket_size(width: int, height: int) -> Optional[int]:
    """Group a frame size. Widescreen crops keep the class of their width.

    Sizes above 4K that are not 8K stay unknown, so a 2160p rule cannot
    match them by accident.
    """
    if width <= 0 and height <= 0:
        return None
    if width >= 7000 or height >= 4000:
        return 4320
    if width > 4096 or height > 2400:
        return None
    if width >= 3200 or height >= 2000:
        return 2160
    if width >= 2400 or height >= 1400:
        return 1440
    if width >= 1800 or height >= 1000:
        return 1080
    if width >= 1200 or height >= 700:
        return 720
    if width >= 900 or height >= 540:
        return 576
    if width >= 600 or height >= 400:
        return 480
    return height or width or None
