"""Judge seats, vendor families, and vendor-rotation enforcement."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from cleanroom.errors import EXIT_FAIL, CleanroomError

ADAPTER_VENDORS = {
    "claude": "anthropic",
    "codex": "openai",
    "gemini": "google",
    "mock": "mock",
}

# Accepted spellings for --author-vendor and explicit judge vendors.
VENDOR_ALIASES = {
    "claude": "anthropic",
    "chatgpt": "openai",
    "codex": "openai",
    "gpt": "openai",
    "deepmind": "google",
    "gemini": "google",
}

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
_VENDOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


@dataclass
class Judge:
    """One review seat."""

    name: str
    adapter: str
    vendor: str | None
    model: str | None = None
    command: str | None = None
    extra_args: list[str] = field(default_factory=list)
    same_vendor: bool = False


def normalize_vendor(vendor: str) -> str:
    value = vendor.strip().lower()
    if not _VENDOR_RE.match(value):
        raise CleanroomError(f"invalid vendor name: {vendor!r}")
    return VENDOR_ALIASES.get(value, value)


def parse_judges(
    judges_arg: str,
    judge_vendors: dict[str, str] | None = None,
    custom_cmds: dict[str, str] | None = None,
    models: dict[str, str] | None = None,
    judge_args: dict[str, list[str]] | None = None,
) -> tuple[list[Judge], list[str]]:
    """Turn `--judges` and its companion options into seats plus warnings.

    A seat is `name` or `name@vendor`. `adapter:label` (for example `mock:a`)
    gives a second seat on the same adapter a distinct name.
    """
    judge_vendors = judge_vendors or {}
    custom_cmds = custom_cmds or {}
    models = models or {}
    judge_args = judge_args or {}

    judges: list[Judge] = []
    seen: set[str] = set()
    for raw in (item.strip() for item in judges_arg.split(",")):
        if not raw:
            continue
        name, _, inline_vendor = raw.partition("@")
        if not _NAME_RE.match(name):
            raise CleanroomError(f"invalid judge name: {raw!r}")
        if name in seen:
            raise CleanroomError(f"duplicate judge name: {name!r}")
        seen.add(name)

        base = name.split(":", 1)[0]
        if name in custom_cmds:
            adapter = "custom"
        elif base in ADAPTER_VENDORS:
            adapter = base
        else:
            known = ", ".join(ADAPTER_VENDORS)
            raise CleanroomError(
                f"unknown judge {name!r}: not a built-in adapter ({known}) "
                f"and no --custom-cmd {name}=... was given"
            )

        declared = {
            normalize_vendor(value)
            for value in (inline_vendor, judge_vendors.get(name, ""))
            if value
        }
        if len(declared) > 1:
            raise CleanroomError(f"judge {name!r} was given two different vendors")
        vendor = declared.pop() if declared else ADAPTER_VENDORS.get(base)

        judges.append(
            Judge(
                name=name,
                adapter=adapter,
                vendor=vendor,
                model=models.get(name),
                command=custom_cmds.get(name),
                extra_args=list(judge_args.get(name, [])),
            )
        )

    if not judges:
        raise CleanroomError("--judges needs at least one judge")
    for flag, mapping in (
        ("--judge-vendor", judge_vendors),
        ("--custom-cmd", custom_cmds),
        ("--model", models),
        ("--judge-args", judge_args),
    ):
        unknown = sorted(set(mapping) - seen)
        if unknown:
            raise CleanroomError(f"{flag} names a judge that is not in --judges: {unknown[0]}")

    warnings: list[str] = []
    families: dict[str, list[str]] = {}
    for judge in judges:
        if judge.vendor is None:
            warnings.append(
                f"judge {judge.name!r} has no declared vendor; rotation cannot be verified for it"
            )
        else:
            families.setdefault(judge.vendor, []).append(judge.name)
    for vendor, names in families.items():
        if len(names) > 1:
            warnings.append(
                f"judges {', '.join(names)} share vendor family {vendor!r}; "
                "their agreement is weaker evidence than cross-vendor agreement"
            )
    return judges, warnings


def enforce_rotation(
    judges: list[Judge],
    author_vendor: str | None,
    allow_same_vendor: bool,
) -> list[str]:
    """Block (or, when explicitly allowed, flag) judges that share the author's vendor."""
    if not author_vendor:
        return [
            "no --author-vendor given; vendor rotation was not enforced for this run",
        ]
    author = normalize_vendor(author_vendor)
    unknown = [judge.name for judge in judges if judge.vendor is None]
    if unknown:
        raise CleanroomError(
            f"cannot enforce rotation: judge {unknown[0]!r} has no vendor "
            f"(use {unknown[0]}@vendor or --judge-vendor {unknown[0]}=vendor)"
        )
    conflicts = [judge for judge in judges if judge.vendor == author]
    if not conflicts:
        return []
    names = ", ".join(judge.name for judge in conflicts)
    if not allow_same_vendor:
        raise CleanroomError(
            f"vendor rotation violated: judge(s) {names} share the author's vendor "
            f"{author!r}. Pick judges from other vendors or pass --allow-same-vendor.",
            EXIT_FAIL,
        )
    for judge in conflicts:
        judge.same_vendor = True
    return [
        f"--allow-same-vendor: judge(s) {names} share the author's vendor {author!r}; "
        "those seats are marked same_vendor in the report",
    ]
