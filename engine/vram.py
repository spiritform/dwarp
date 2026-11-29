"""How full the card is, and the one question worth asking about it.

A render that runs a card out of VRAM on Windows does not always fail politely. Once the driver
starts spilling textures and weights back across the bus to keep going, the whole machine can
stall hard enough to take the desktop with it -- and what you get is not a Python traceback you
can read, it is a reboot. So rather than wait for an allocation to fail, DWARP watches the gauge
and stops itself while there is still room on it.

The catch is that "used", as the driver reports it, is not "needed". Torch holds on to blocks it
has finished with so it can hand them straight back out again -- that is its allocator working as
intended, and it is why a long render sits near the top of the gauge without being anywhere near
trouble. A reading over the ceiling is therefore never the answer by itself: the cache is given
back to the driver first, and only a card still over the line after that is genuinely running out.

Nothing here imports torch at module level: the server asks these questions long before a render
has any business paying for a torch import.
"""
from __future__ import annotations

GB = 1024 ** 3


class NotEnoughVram(RuntimeError):
    """The ceiling was reached. Raised instead of letting the card fill, so a render stops with
    something to read rather than taking the machine down with it."""


def reading() -> tuple[float, float] | None:
    """(used, total) in GB, straight from the driver -- so other programs' VRAM counts too, which
    is the point: a browser full of video is as capable of filling the card as a render is.
    None when there is no CUDA card to ask, which turns every check below into a no-op."""
    try:
        import torch
        if not torch.cuda.is_available():
            return None
        free, total = torch.cuda.mem_get_info()
    except Exception:                          # no driver, no card, a torch too old to ask
        return None
    return (total - free) / GB, total / GB


def default_ceiling() -> float:
    """What to offer for a card nobody has set a ceiling for: a little under the whole of it,
    rounded to a tenth so the number in Settings reads like a number someone chose."""
    r = reading()
    return 0.0 if r is None else max(1.0, round(r[1] - 0.4, 1))


def check(ceiling: float, where: str = "") -> None:
    """Raise if the card is over `ceiling` GB with no cache left to give back. 0 turns it off.

    `where` says what was about to happen, so the message names the moment rather than leaving you
    to guess which of two hundred frames it was."""
    if ceiling <= 0:
        return
    r = reading()
    if r is None or r[0] <= ceiling:
        return
    import torch
    torch.cuda.empty_cache()                   # give back what torch is merely holding, then look again
    used, total = reading() or r
    if used <= ceiling:
        return
    raise NotEnoughVram(
        f"not enough VRAM{f' {where}' if where else ''}: {used:.1f} GB of {total:.1f} GB in use, "
        f"over the {ceiling:.1f} GB ceiling. Stopped before the card filled up. Try a smaller "
        f"Size, a shorter clip, or raise the ceiling in Settings.")
