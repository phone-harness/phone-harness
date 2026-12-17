"""Agent-editable phone helpers.

Add task-specific primitives here. Core helpers from phone_harness.helpers
load this file at import time; anything defined here is available in
phone-harness scripts alongside the core helpers.
"""


def tap_icon(label, index=0):
    """Tap a Home-Screen app icon by its label.

    Learned: tapping the label text itself does NOT launch the app in the
    mirrored Home Screen — the tappable icon is ~35 points above the label.
    Verified against Weather (label tap: no-op; icon tap: launches).
    """
    from phone_harness.helpers import find_text, tap
    hits = find_text(label)
    if not hits:
        raise RuntimeError(f"no Home-Screen label matching {label!r}")
    h = hits[index]
    tap(h["x"], h["y"] - 35)
    return h


def _same_handle(expect, handle):
    """Whole-handle comparison. Emails match exactly (case aside). Phone numbers
    match on their digits: at least 10, the last 10 equal, and the country code
    equal when both give one. Anything shorter or of the other kind is no match."""
    import re
    expect, handle = expect.strip(), handle.strip()
    if "@" in expect or "@" in handle:
        return expect.lower() == handle.lower()
    a, b = re.sub(r"\D", "", expect), re.sub(r"\D", "", handle)
    if len(a) < 10 or len(b) < 10 or a[-10:] != b[-10:]:
        return False
    return a[:-10] == b[:-10] or not a[:-10] or not b[:-10]


def text_contact(contact, text, send=True, expect=None):
    """Text one saved contact from the Messages app on an iPhone Mirroring phone.

    `contact` is the full name as the phone shows it ("Sam Lee"). Anything less
    than an exact match raises a ValueError and sends nothing; the contacts it
    could have meant are on the exception's `.candidates`, kept out of its
    message so they stay off logs. The row must be a saved contact, with a
    phone number or email under the name (a group that shares the name is not).
    `expect`, a full phone number or email, must also equal that handle, for
    anyone who can't risk two contacts with one name. With send=False it stops
    with the message typed and unsent.
    Returns {to, handle, text, sent, status}; status is Messages' own "Delivered" or
    "Sent" label when one is visible.
    """
    import re, subprocess, time
    from difflib import SequenceMatcher
    from phone_harness.helpers import (
        find_text, home, open_app, screen, screen_info, tap, tap_text, type_text,
        wait_for_text, wait_stable)

    def at(fx, fy):
        w = screen_info()["window"]
        return w["x"] + fx * w["w"], w["y"] + fy * w["h"]

    def close_sheet(ours):
        tap(*at(0.88, 0.16))
        wait_stable()
        if find_text("Delete Draft"):
            if not ours:
                raise RuntimeError("an unsent draft is open in Messages; send or delete it first")
            tap_text("Delete Draft")
            wait_stable()

    def wait_until(check, seconds):
        end = time.time() + seconds
        while not check():
            if time.time() > end:
                return False
            time.sleep(0.3)
        return True

    def composer():
        """The empty message field's placeholder, in the composer strip at the
        bottom of the window and nowhere else; the lowest match wins."""
        w = screen_info()["window"]
        hits = [o for o in find_text("iMessage", exact=True) + find_text("Text Message", exact=True)
                if o["y"] >= w["y"] + 0.85 * w["h"]]
        return max(hits, key=lambda o: o["y"]) if hits else None

    def norm(s):
        return "".join(c for c in s.lower() if c.isalnum())

    if not norm(text):
        raise ValueError("nothing to send")
    if len(text) > 150:
        raise ValueError("message too long to verify before sending; keep it under 150 characters")

    if not find_text("Edit", exact=True):   # not already on the Messages list
        home()                              # a known start, not a half-open Spotlight
        open_app("Messages")
    for _ in range(3):                      # the compose button is on the list only
        if find_text("Edit", exact=True):
            break
        if find_text("New Message") or find_text("New iMessage"):
            close_sheet(ours=False)         # a compose sheet left open
        else:
            tap(*at(0.12, 0.14))            # back out of an open thread
            wait_stable()
    else:
        raise RuntimeError("could not reach the Messages list")
    tap(*at(0.85, 0.93))
    if not wait_for_text("New", timeout=5):
        raise RuntimeError("the new-message sheet did not open")
    type_text(contact, keystrokes=True)
    wait_stable()

    want = contact.strip().lower()
    handle_re = r"\+?[\d\s().-]{7,}|\S+@\S+"

    def lookup():
        """One look at the results: the rows that could be a contact, the exact
        name matches among them, and the number or email printed under a match."""
        shown, w = screen(), screen_info()["window"]
        rows = [o for o in shown if o["y"] > w["y"] + 0.17 * w["h"] and "," not in o["text"]
                and "&" not in o["text"] and not o["text"].startswith(("+", "To:"))]
        pick = [o for o in rows if o["text"].strip().lower() == want]
        handle = ""
        if len(pick) == 1:
            below = [o for o in shown if 0 < o["y"] - pick[0]["y"] < 0.05 * w["h"]]
            handle = min(below, key=lambda o: o["y"])["text"].strip() if below else ""
        return rows, pick, handle

    def key(found):
        """What identifies the match: where it sits and what is printed under it."""
        return (len(found[1]), found[1] and round(found[1][0]["y"] / 4), found[2])

    # Results fill in and re-sort for a moment: the name can show before its
    # number does. Act only on two identical looks in a row.
    rows, pick, handle = last = lookup()
    for _ in range(8):
        time.sleep(0.3)
        again = lookup()
        settled = key(again) == key(last) and re.fullmatch(handle_re, again[2]) is not None
        rows, pick, handle = last = again
        if settled:
            break
    if len(pick) != 1:
        near = [o["text"] for o in rows if want in o["text"].lower()]
        close_sheet(ours=True)              # only the name we typed is in it
        err = ValueError(f"{len(near)} contacts could match; use the full name exactly as shown")
        err.candidates = near
        raise err
    if not re.fullmatch(handle_re, handle):
        close_sheet(ours=True)
        raise ValueError("that row has no phone number or email under it, so it may not be a saved contact; nothing was sent")
    if expect is not None and not _same_handle(expect, handle):
        close_sheet(ours=True)
        raise ValueError("the contact's number or email is not the expected one; nothing was sent")
    if key(lookup()) != key((rows, pick, handle)):      # moved since we looked
        close_sheet(ours=True)
        raise RuntimeError("the contact list changed before the tap; nothing was sent")
    tap(pick[0]["x"], pick[0]["y"])
    wait_stable()
    if not wait_until(lambda: any(o["text"].strip().lower() == f"to: {want}" for o in screen()), 2):
        raise RuntimeError("the To: line does not show the contact; nothing was sent")

    field = composer()
    if not field:
        raise RuntimeError("could not find the message field")
    fy = field["y"]
    tap(field["x"], fy)
    # What was on the clipboard before we overwrite it: a stale paste would be this.
    prior = norm(subprocess.run(["pbpaste"], capture_output=True, text=True).stdout)
    type_text(text)
    wait_stable()
    # Only the field's own area counts, not a bubble higher up that says the
    # same thing. A paste lands a moment after the screen looks still and can
    # land the clipboard's old text, so look for up to 8 s. The whole message
    # has to match, give or take OCR slips: a stale, cut-off or padded field
    # scores low and nothing is sent.
    want_text = norm(text)

    def in_field():
        w = screen_info()["window"]
        floor = fy - w["h"] * (0.03 + 0.022 * (len(text) // 30))
        got = norm("".join(o["text"] for o in screen()
                           if o["y"] >= floor and o["text"].strip() != "+"))
        if re.findall(r"\d+", got) != re.findall(r"\d+", want_text):
            return False                    # a changed number is never an OCR slip
        close = SequenceMatcher(None, want_text, got).ratio()
        return close >= 0.92 and (not prior or prior == want_text
                                  or SequenceMatcher(None, prior, got).ratio() < close)
    if not wait_until(in_field, 8):
        raise RuntimeError("the message did not appear in the field; nothing was sent")
    if not send:
        return {"to": pick[0]["text"], "handle": handle, "text": text, "sent": False, "status": None}
    tap(*at(0.86, 0.94))
    wait_stable()
    status = next((o["text"] for o in screen() if o["text"] in ("Delivered", "Sent")), None)
    cleared = composer() is not None
    return {"to": pick[0]["text"], "handle": handle, "text": text, "sent": cleared, "status": status}
