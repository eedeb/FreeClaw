"""Sensitive information in what an agent sends out. From Talon (FreeClaw's
hosted version).

Checked by the permission gate (src/app_permissions.py) on every call that
sends something to someone (an email, a message, a post), whatever the
person's Settings → Permissions say, in two tiers:

  * never sent: a payment card number (13–19 digits that pass the Luhn
    check) or a US Social Security number. The call is refused and nothing
    goes out, even when asked: no message needs one in it.
  * asked first: bank account and routing numbers, an IBAN, a passport or
    driver's licence number, and health details (a diagnosis, medication,
    test results...). The call gets an approval card even where sending is
    set to "allow" — unless the person's own message this turn already has
    that same detail in it, which is them saying to send it.

What's found is named by its kind only; the value is never logged or
repeated back.
"""
import re

# ── never sent ───────────────────────────────────────────────

_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
_SSN = re.compile(r"(?<!\d)(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?!\d)")


def _luhn(digits):
    total, odd = 0, True
    for ch in reversed(digits):
        d = int(ch)
        if not odd:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        odd = not odd
    return total % 10 == 0


# A number named as something else (an order, a parcel, a booking) isn't a
# card, even when its digits happen to pass the Luhn check (one in ten do).
_NOT_A_CARD = re.compile(r"\b(?:order|tracking|track|parcel|shipment|confirmation|conf|invoice|receipt|"
                         r"booking|reference|ref|ticket|case|transaction|txn|serial|isbn|upc|ean|imei)\b"
                         r"[\s#:.no-]{0,12}$", re.I)


def _is_card(m, text):
    digits = re.sub(r"\D", "", m.group())
    # Card numbers start 3-6 (Amex, Visa, Mastercard, Discover...); a run of
    # one digit, or a phone number's 10/11, isn't one.
    if not (13 <= len(digits) <= 19 and digits[0] in "3456" and len(set(digits)) > 1 and _luhn(digits)):
        return False
    return not _NOT_A_CARD.search(text[max(0, m.start() - 30):m.start()])


def _cards(text):
    return [m.group() for m in _CARD.finditer(text) if _is_card(m, text)]


# ── asked first ──────────────────────────────────────────────

_NUMBERISH = r"[A-Z0-9][A-Z0-9 -]{4,22}[A-Z0-9]"
_ASK = (
    ("a bank account or routing number",
     re.compile(r"\b(?:account|acct|routing|aba|sort code|bsb)\s*(?:no\.?|number|#)?\s*[:#]?\s*(\d[\d -]{5,20}\d)", re.I)),
    ("an IBAN", re.compile(r"\b([A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?)\b")),
    ("a passport number", re.compile(r"\bpassport\s*(?:no\.?|number|#)?\s*[:#]?\s*(" + _NUMBERISH + r")", re.I)),
    ("a driver's licence number",
     re.compile(r"\b(?:driver'?s?\s*licen[cs]e|DL)\s*(?:no\.?|number|#)?\s*[:#]?\s*(" + _NUMBERISH + r")", re.I)),
    ("health details", re.compile(
        r"\b(diagnos(?:is|ed|es)|prescri(?:ption|bed)|medication|dosage|blood test|lab results?|"
        r"test results?|biopsy|chemotherapy|HIV|STD|STI|pregnan(?:t|cy)|miscarriage|psychiatri\w*|"
        r"antidepressant\w*|therap(?:ist|y session)|mental health|medical records?)\b", re.I)),
)


def _strings(value, out):
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _strings(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _strings(v, out)
    return out


def _bare(text):
    return re.sub(r"[\s-]", "", str(text or "")).lower()


def check(args, own_words=""):
    """("never", what) | ("ask", what) | (None, "") for a call's arguments.
    `own_words`: the person's own message this turn; an asked-first detail
    that's in it was theirs to send."""
    text = "\n".join(_strings(args, []))
    if not text:
        return None, ""
    if _cards(text):
        return "never", "a payment card number"
    if _SSN.search(text):
        return "never", "a Social Security number"
    mine = str(own_words or "")
    mine_bare = _bare(mine)
    for what, pattern in _ASK:
        for m in pattern.finditer(text):
            found = m.group(1) if m.groups() else m.group()
            if what == "health details":
                if not re.search(r"\b" + re.escape(found) + r"\b", mine, re.I):
                    return "ask", what
            elif _bare(found) not in mine_bare:
                return "ask", what
    return None, ""


def mask(text):
    """`text` with card numbers and Social Security numbers hidden, for what
    is shown on its own (a routine's result, say)."""
    text = str(text or "")

    def card(m):
        return "•••• " + re.sub(r"\D", "", m.group())[-4:] if _is_card(m, text) else m.group()
    return _SSN.sub("•••-••-••••", _CARD.sub(card, text))


NEVER_TEXT = ("This was NOT done ({label}): it has {what} in it, which your agent never sends. "
              "Nothing was sent. Send it again without that.")
ASK_TEXT = "it has {what} in it"
