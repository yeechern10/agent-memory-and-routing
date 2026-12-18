"""Resolve an eligible worker locally. Dispatch stays with the coordinator."""
import argparse
import json
from pathlib import Path

if __package__:
    from .backends import Unavailable
    from .routing_config import AUDITOR, Catalog, DIRECT, ERRORS, ROLES, Store, common_options, coordinator
else:
    from backends import Unavailable
    from routing_config import AUDITOR, Catalog, DIRECT, ERRORS, ROLES, Store, common_options, coordinator


READ_ONLY = {"reader", "examiner", AUDITOR}
UNVERIFIED = "Antigravity read-only mode is unverified in direct mode"


def read_only_unverified(candidate, role, backend):
    return (candidate != DIRECT and candidate["agent"] == "antigravity" and role in READ_ONLY
            and backend is not None and backend.mode == "direct")


WORK_ROLES = {"implementation": "writer", "research": "reader", "review": "examiner"}


def verification(policy, change, rounds, repeated=False, incapable=False, mandatory=False):
    independent = mandatory or policy["mode"] == "strict" or (
        policy["mode"] == "risk-based" and change in {"feature", "refactor", "security"})
    if rounds >= policy["max_fix_rounds"]:
        fixer = "stop"
    elif repeated or incapable or rounds >= policy["escalate_after"]:
        fixer = "escalated-fixer"
    else:
        fixer = "fixer"
    return {"independent": independent, "on_failure": fixer}


def resolve(store, args):
    if args.as_role != "coordinator":
        return DIRECT
    auditing = args.role == AUDITOR
    if auditing and not args.deep_audit:
        return DIRECT
    coordinator(args.as_role)
    status = store.status()
    if not status["enabled"] and not (args.manual or args.task or args.require_worker):
        return DIRECT
    key = status["project"] or status["default"]
    if not key:
        if auditing and not (args.task or args.require_worker):
            return DIRECT
        if args.task or args.manual or args.session_route or args.require_worker:
            raise ValueError("Select an eligible provider and load a preset first")
        return DIRECT
    preset = store.preset(key)
    if auditing and preset["roles"].get(AUDITOR, [DIRECT]) == [DIRECT]:
        if args.task or args.require_worker:
            raise ValueError("Memory Auditor is disabled. Enable it in the preset first")
        return DIRECT
    review = None
    if args.change:
        review = verification(preset["verification"], args.change, args.rounds, args.repeated,
                              args.incapable, args.mandatory)
        if not getattr(args, "work", None):
            return review
        if args.work == "review" and not review["independent"]:
            return dict(DIRECT, action="local", reason="Preset permits coordinator review", review=review)
    if args.attempt and not args.previous_stopped:
        raise ValueError("Confirm previous worker stopped or failed to launch")
    override = args.task or args.session_route
    if override:
        agent, model, effort = override
        if agent not in preset["providers"]:
            raise ValueError("Provider excluded. Ask before changing provider selection")
        chain = [{"agent": agent, "model": model, "effort": effort}]
    else:
        chain = preset["roles"][args.role]
    backend = None
    if any(candidate != DIRECT for candidate in chain[args.attempt:]):
        try:
            backend = store.backend()
        except Unavailable as error:
            return {"action": "blocked", "via": "orca", "option": "direct", "reason": str(error)}
    catalog = Catalog(store.base, args.session, preset, args.refresh or args.attempt > 0, backend)
    skipped = []
    for index, candidate in enumerate(chain):
        if index < args.attempt:
            continue
        if read_only_unverified(candidate, args.role, backend):
            skipped.append({"index": index, "agent": candidate["agent"], "reason": UNVERIFIED})
            continue
        if not catalog.supports(candidate):
            continue
        if candidate == DIRECT:
            if getattr(args, "work", None) == "review":
                raise ValueError("Independent review required. Ask the owner for an examiner route")
            if args.require_worker or args.task:
                raise ValueError("Explicit worker request requires owner input")
        elif args.running >= min(args.capacity, preset["max_parallel_workers"]):
            return {"action": "wait", "reason": "concurrency limit"}
        result = dict(candidate)
        if candidate != DIRECT:
            result["via"] = catalog.backend.mode
        if getattr(args, "work", None):
            result.update(role=args.role, action="local" if candidate == DIRECT else "dispatch")
            if candidate == DIRECT:
                result["reason"] = "Approved route selects direct execution"
            if review is not None:
                result["review"] = review
        if auditing and candidate != DIRECT:
            result.update(read_only=True, can_delegate=False, report="findings, file:line evidence, proposals")
        if index:
            result["fallback_index"] = index
        if args.explain:
            source = "task" if args.task else "session" if override else key
            result.update(role=args.role, source=source, remaining=chain[index + 1:],
                          effective="unknown until confirmed by worker")
            if skipped:
                result["skipped"] = skipped
        return result
    why = f" ({UNVERIFIED})" if skipped else ""
    raise ValueError("No verified approved route remains" + why + ". Ask the owner before substituting")


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("Expected a nonnegative count")
    return number


def role_name(value):
    if value == "general":
        raise argparse.ArgumentTypeError(
            "general was removed; use reader for research or writer for implementation")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    common_options(parser)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("role", nargs="?", type=role_name, choices=(*ROLES, AUDITOR))
    target.add_argument("--work", choices=tuple(WORK_ROLES),
                        help="Resolve a work item and include its review policy when --change is supplied")
    parser.add_argument("--deep-audit", action="store_true",
                        help="Owner explicitly requested deep review and local checks ran first")
    parser.add_argument("--manual", action="store_true", help="Explicit single-task routing")
    parser.add_argument("--require-worker", action="store_true")
    parser.add_argument("--task", nargs=3, metavar=("AGENT", "MODEL", "EFFORT"))
    parser.add_argument("--session-route", nargs=3, metavar=("AGENT", "MODEL", "EFFORT"))
    parser.add_argument("--attempt", type=nonnegative, default=0, help="Next zero-based chain index")
    parser.add_argument("--previous-stopped", action="store_true")
    parser.add_argument("--running", type=nonnegative, default=0)
    parser.add_argument("--capacity", type=nonnegative, default=3)
    parser.add_argument("--explain", action="store_true")
    parser.add_argument("--change", choices=("docs", "mechanical", "fix", "feature", "refactor", "security"))
    parser.add_argument("--rounds", type=nonnegative, default=0)
    for flag in ("repeated", "incapable", "mandatory"):
        parser.add_argument("--" + flag, action="store_true")
    args = parser.parse_args()
    if args.work:
        args.role = WORK_ROLES[args.work]
        if args.work in ("implementation", "review") and not args.change:
            parser.error(f"--work {args.work} requires --change")
    try:
        result = resolve(Store(args.cli, Path.home(), Path.cwd()), args)
        print(json.dumps(result, separators=(",", ":")))
    except ERRORS as error:
        parser.exit(2, f"Routing paused: {error}\n")


if __name__ == "__main__":
    main()
