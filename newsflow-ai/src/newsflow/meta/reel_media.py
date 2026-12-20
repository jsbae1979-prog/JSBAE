"""Prepare a temporary Instagram upload from already hash-verified MP4 bytes."""
import subprocess
import tempfile
from pathlib import Path

from newsflow.video.engine import FFmpegAdapter, RenderError
from newsflow.video.tts import local_process_env

from .contracts import MetaError
from .media import LIMIT, validate_media


def upload_copy(raw, *, ffmpeg=None):
    validate_media(raw, "video")
    try:
        executable = FFmpegAdapter.executable("ffmpeg", ffmpeg)
        with tempfile.TemporaryDirectory(prefix="newsflow-ig-") as name:
            source, target = Path(name) / "source.mp4", Path(name) / "reel.mp4"
            source.write_bytes(raw)
            subprocess.run(
                [str(executable), "-nostdin", "-v", "error", "-protocol_whitelist", "file",
                 "-f", "mov", "-i", str(source), "-map", "0:v:0", "-map", "0:a:0?",
                 "-map_metadata", "-1", "-map_chapters", "-1",
                 "-vf", "scale=w='min(1080,iw)':h=-2", "-pix_fmt", "yuv420p",
                 "-c:v", "libx264", "-preset", "fast", "-crf", "22", "-bf", "0",
                 "-maxrate", "6M", "-bufsize", "12M", "-threads", "2",
                 "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "128k",
                 "-movflags", "+faststart", "-use_editlist", "0", str(target)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                check=True, timeout=300, env=local_process_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if target.stat().st_size > LIMIT:
                raise MetaError("media")
            data = target.read_bytes()
            validate_media(data, "video")
            return data
    except (OSError, subprocess.SubprocessError, RenderError):
        raise MetaError("media") from None
