"""Classify web 3D separately from native Blender work."""
import re

WEB_3D = re.compile(r"\b(?:three[.\s-]*js|webgl|webgpu|babylon[.\s-]*js)\b", re.I)
WEB_3D_WORK = re.compile(r"\b(?:make|build|create|write|code|implement|generate|show|render|add|fix|debug|update|edit|port|convert|preview)\b", re.I)
NO_BLENDER = re.compile(r"\b(?:without(?:\s+using)?|(?:don.t|do not|never)\s+(?:open|use|launch|start)|no|not(?:\s+in)?)\s+(?:the\s+)?blender\b", re.I)
IN_BLENDER = re.compile(r"\b(?:open|start|launch|switch\s+to|use|using|in|into|with|from|inside)\s+(?:the\s+)?blender\b|(?<!\w)[^\s]+\.blend\b", re.I)


def blender_requested(text: str) -> bool:
    return not NO_BLENDER.search(text) and bool(IN_BLENDER.search(text))


def is_web_3d_work(text: str) -> bool:
    return bool(WEB_3D.search(text) and WEB_3D_WORK.search(text) and not blender_requested(text))
