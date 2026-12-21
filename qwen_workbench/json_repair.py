import json


def try_repair_json(raw: str) -> object:
    """Attempt to repair truncated JSON from llama.cpp tool_call arguments.

    Returns a parsed dict on success, or None if all heuristics fail.
    Never raises.
    """
    if not raw or not isinstance(raw, str):
        return None

    # Fast path: already valid JSON.
    try:
        result = json.loads(raw)
        if isinstance(result, dict):
            return result
        return None
    except (json.JSONDecodeError, ValueError):
        pass

    s = raw.rstrip()
    if not s:
        return None

    # Must start with { to be a tool_call arguments object.
    if s[0] != '{':
        return None

    try:
        s = _close_open_string(s)
        s = _remove_trailing_comma(s)
        s = _close_brackets(s)

        # Final attempt at parsing the repaired string.
        result = json.loads(s)
        if isinstance(result, dict):
            return result
    except (json.JSONDecodeError, ValueError, IndexError):
        pass

# ── Helpers ──────────────────────────────────────────────────────────────

def _close_open_string(s: str) -> str:
    """If the string ends inside an unclosed quote, close it."""
    in_string = False
    escape = False
    for ch in s:
        if escape:
            escape = False
            continue
        if ch == '\\' and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
    if in_string:
        # Back up past a trailing backslash so we don't escape the closing quote.
        if s.endswith('\\'):
            s = s[:-1]
        s += '"'
    return s


def _remove_trailing_comma(s: str) -> str:
    """Remove a trailing comma before a closing brace or bracket."""
    # Work outside strings only.
    result = []
    in_string = False
    escape = False
    i = 0
    while i < len(s):
        ch = s[i]
        if escape:
            escape = False
            result.append(ch)
            i += 1
            continue
        if ch == '\\' and in_string:
            escape = True
            result.append(ch)
            i += 1
            continue
        if ch == '"':
            in_string = not in_string
            result.append(ch)
            i += 1
            continue
        if not in_string and ch == ',':
            # Look ahead past whitespace for } or ].
            j = i + 1
            while j < len(s) and s[j] in (' ', '\t', '\n', '\r'):
                j += 1
            if j < len(s) and s[j] in ('}', ']'):
                # Skip this comma.
                i += 1
                continue
        result.append(ch)
        i += 1
    return ''.join(result)


def _close_brackets(s: str) -> str:
    """Track a stack of open brackets/braces and close them in reverse order."""
    stack = []  # list of (char, position)
    in_string = False
    escape = False

    for ch in s:
        if escape:
            escape = False
            continue
        if ch =='\\' and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch in ('{', '['):
            stack.append(ch)
        elif ch == '}':
            if stack and stack[-1] == '{':
                stack.pop()
        elif ch == ']':
            if stack and stack[-1] == '[':
                stack.pop()

    # Close any remaining open brackets from innermost to outermost.
    closing = []
    for opener in reversed(stack):
        closing.append('}' if opener == '{' else ']')
    return s + ''.join(closing)


