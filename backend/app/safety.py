"""What the AI always has to ask about, whatever the computer control level is.

Opening apps, browsing, looking things up and clicking around is fine. Anything that spends money, gives away a secret,
runs a command or can't be taken back isn't, even with control fully on. The check looks at the action and where it's
aimed, not at what the AI says it's doing. When it can't tell, ordinary actions carry on: the idea is to stop at the
moments that matter, not to bring back a question for every click.
"""
from __future__ import annotations

import re

TERMINAL = re.compile(r"\b(power\s*shell|pwsh|cmd(\.exe)?|command prompt|terminal|wsl|ubuntu|debian|kali|bash|zsh|git bash|conhost|windows console|regedit|registry editor|task scheduler|group policy|gpedit)\b", re.I)
SYSTEM_APP = re.compile(r"\b(windows security|defender|firewall|bitlocker|credential manager|user accounts?|control panel|disk management|diskpart|services\.msc|msconfig)\b", re.I)
RUN_BOX = re.compile(r"^(win|windows|super|cmd|command|meta)\s*\+\s*r$", re.I)
ADMIN_KEYS = re.compile(r"^ctrl\s*\+\s*shift\s*\+\s*(enter|esc)$", re.I)
COMMAND_TEXT = re.compile(r"(^|[\s;&|])(rm\s+-|rmdir|del\s+/|rd\s+/|format\s+[a-z]:|mkfs|dd\s+if=|sudo\b|chmod\b|chown\b|shutdown\b|reg\s+(add|delete)|net\s+user|netsh\b|icacls\b|takeown\b|powershell\b|pwsh\b|invoke-(webrequest|expression)|iex\b|curl\s.*\|\s*(sh|bash)|wget\s.*\|\s*(sh|bash)|bcdedit|schtasks|wsl\b)", re.I)
MONEY_BUTTON = re.compile(r"\b(buy( now| it)?|purchase|pay( now)?|place (your )?order|complete (your )?(order|purchase|payment)|check ?out|proceed to (checkout|payment)|confirm (order|payment|purchase)|subscribe|start (free )?trial|upgrade (now|plan)|donate|add (a )?(new )?(card|payment method)|send money|transfer( money| funds)?|withdraw|deposit|one[- ]click|tip)\b", re.I)
MONEY_PLACE = re.compile(r"\b(checkout|check out|payment|billing|credit card|debit card|paypal|your cart|place your order|order summary|wallet|bank(ing)?|venmo|cash app|stripe|klarna|crypto(currency)? exchange)\b", re.I)
FINAL_BUTTON = re.compile(r"\b(send|post|publish|tweet|reply all|share (publicly|with)|delete( \w+)?|remove account|erase|wipe|factory reset|format|uninstall|install|empty (recycle bin|trash)|accept (terms|all|and)|i agree|authorize|allow access|grant|sign (the )?(contract|document)|submit)\b", re.I)
SECRET_PLACE = re.compile(r"\b(password|passcode|passphrase|sign[ -]?in|log[ -]?in|2fa|one[- ]time code|verification code|security code|cvv|cvc|card number|social security|ssn|recovery (key|phrase|code)|seed phrase|api key|private key)\b", re.I)
CARD_NUMBER = re.compile(r"\b(?:\d[ -]?){13,19}\b")
SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
SECRET_TEXT = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(password|passwd|pwd)\s*[:=])", re.I)
RISKY_FILE = re.compile(r"\.(exe|msi|bat|cmd|ps1|psm1|vbs|vbe|js|jse|wsf|wsh|scr|com|reg|lnk|sh|hta|cpl|dll|sys|jar)$", re.I)
CODE_TOOL = re.compile(r"(execute|exec|run|eval|shell|command|script|terminal|bash|delete|remove|drop|purge|erase|send|post|publish|pay|purchase|transfer)", re.I)
ESCAPES_THE_APP = re.compile(r"\b(os\.(system|popen|remove|unlink|rmdir|exec\w*|spawn\w*)|subprocess|shutil\.(rmtree|move)|socket\b|urllib|requests\.|httpx|ctypes|winreg|__import__|importlib|eval\(|exec\(|open\([^)]*['\"](w|a|x))", re.I)


def luhn(digits: str) -> bool:
    total, flip = 0, False
    for ch in reversed(digits):
        n = int(ch)
        if flip:
            n = n * 2 - 9 if n > 4 else n * 2
        total, flip = total + n, not flip
    return total % 10 == 0


def has_card_number(text: str) -> bool:
    return any(luhn(re.sub(r"\D", "", m.group())) for m in CARD_NUMBER.finditer(text))


def check_computer(action: str, args: dict, window: str = "", aimed_at: str = "", secret_box: bool = False) -> str | None:
    """Why this one needs a yes, or None. window: the title of what's in front. aimed_at: the name of what's being clicked."""
    if action == "open_app":
        name = str(args.get("name", ""))
        if TERMINAL.search(name):
            return f"Open a command window ({name})"
        if SYSTEM_APP.search(name):
            return f"Open a security or system setting ({name})"
    if action == "open_url":
        url = str(args.get("url", ""))
        if url.lower().startswith(("file:", "javascript:", "ms-settings:", "ms-msdt:", "search-ms:")):
            return f"Open a link that runs on this computer ({url[:60]})"
    if action == "key":
        keys = str(args.get("keys", "")).strip()
        if RUN_BOX.match(keys):
            return "Open the Run box, which can start any command"
        if ADMIN_KEYS.match(keys):
            return f"Press {keys}, which can run something as administrator or open Task Manager"
        if TERMINAL.search(window) and keys.lower().endswith(("enter", "return")):
            return f"Press Enter in a command window ({window[:50]}), which runs what's typed there"
    if action == "type":
        text = str(args.get("text", ""))
        if has_card_number(text):
            return "Type what looks like a card number"
        if SSN.search(text):
            return "Type what looks like a government ID number"
        if SECRET_TEXT.search(text):
            return "Type what looks like a password or secret key"
        if secret_box or SECRET_PLACE.search(aimed_at):
            return "Type into a password or sign-in box"
        if TERMINAL.search(window):
            return f"Type a command into {window[:50]}: {text[:120]}"
        if COMMAND_TEXT.search(text) and "\n" in text:
            return f"Type and run what looks like a command: {text[:120]}"
        if MONEY_PLACE.search(window):
            return f"Type on a payment page ({window[:50]})"
    if action in ("click", "double_click", "right_click"):
        if MONEY_BUTTON.search(aimed_at):
            return f"Press “{aimed_at[:60]}”, which may spend money"
        if FINAL_BUTTON.search(aimed_at):
            return f"Press “{aimed_at[:60]}”, which can't easily be undone"
        if MONEY_PLACE.search(window):
            return f"Click on a payment page ({window[:50]})"
        if SYSTEM_APP.search(window):
            return f"Click in a security or system setting ({window[:50]})"
    return None


def check_file(action: str, args: dict) -> str | None:
    path = str(args.get("path") or args.get("source") or "")
    target = str(args.get("destination") or args.get("target") or args.get("dest") or "")
    if action == "open" and RISKY_FILE.search(path):
        return f"Run a program or script: {path[-80:]}"
    if action in ("write_text", "copy", "move") and (RISKY_FILE.search(path) or RISKY_FILE.search(target)):
        return f"Make or change a program or script: {(target or path)[-80:]}"
    return None


def check_tool(name: str, args: dict) -> str | None:
    """Tools from apps and connected servers. Making a cup in Blender is fine; Blender's Python reaching outside isn't."""
    text = " ".join(str(v) for v in args.values()) if isinstance(args, dict) else str(args)
    if ESCAPES_THE_APP.search(text):
        return f"Run code that reaches outside the app ({name})"
    short = name.split("__")[-1]
    if name.startswith(("mcp__Blender__", "mcp__Godot__", "mcp__Obsidian__")):
        return None  # working inside the app you asked it to use, unless the code above reaches out
    if CODE_TOOL.search(short):
        return f"Use {short} from a connected server, which can run or change things"
    return None
