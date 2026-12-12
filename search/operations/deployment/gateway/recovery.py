"""Resume or abort an interrupted gateway switch.

A switch from release A to release B that fails after its intent leaves
``gateway-switch/``. ``switch-gateway --resume`` from B's checkout completes
it; ``switch-gateway --abort`` from A's checkout routes A again. Neither
retries anything by itself.

Each run reads the journal, both bindings, the active pointer and the
gateway container, and accepts only what a switch or an earlier recovery
leaves behind: A's activation records and route, in A's binding or moved
into the journal, still the ones the pointer names; B's preparation still
the one the intent names; and at most one gateway container, which must be
the one these records expect. Anything else is refused and ``stop-gateway``
stays the last resort.

The release to route (the target) then serves in one of three ways:

* kept: the target's own recorded gateway still runs (A before its stop, or
  B once it started). It is proved against its record and gets a fresh
  activation with a reload and a new search probe; the site stays up.
* replaced: the other release's recorded gateway still runs. Everything is
  proved while it serves. It then drains for up to two seconds and the
  target's gateway starts. Requests still in flight must be resent.
* started: no gateway serves, so the site is already down. A leftover
  container is removed, everything is proved, and the target's gateway
  starts.

Activation records, routes and previous records that a recovery sets aside
move into ``gateway-switch/recovery-N/`` and are retired with the journal.

A switch or recovery killed by a signal leaves its receipt ``started``,
which blocks every product operation. ``close_interrupted`` closes that one
receipt as failed when the journal shows it is the run that left the
journal and that it published no pointer.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import time

from search.operations.catalog import execution
from search.operations.config import ProductConfig
from search.operations.deployment import composition, runtime_docker
from search.operations.deployment.gateway import (
    activation,
    bindings,
    preparation as gateway,
    probe_runtime,
    runtime as gateway_runtime,
    switch,
)
from search.operations.deployment.images import build as image_build
from search.operations.deployment.release import controller as release
from search.operations.deployment.release import peer as release_peer
from search.operations.shared import phase_timer, private_io
from search.operations.state import (
    StateStore,
    close_interrupted as close_receipt,
    started_receipts,
)


ACTIONS = frozenset({"resume", "abort"})
JOURNAL_FILES = {"intent.json", "stopped.json", "exchanged.json"}
JOURNAL_ENTRIES = JOURNAL_FILES | {
    "activation",
    "active.conf",
    "previous.json",
    switch.SWAP_BINDING,
}
ASIDE = re.compile(r"recovery-([1-9][0-9]{0,3})")
INTENT_FIELDS = {
    "schema_version",
    "status",
    "pointer_sha256",
    "from_release_project",
    "from_revision",
    "to_release_project",
    "to_revision",
    "to_prepared_sha256",
    "drain_seconds",
}

# Codes this module raises; a test keeps them in step with its literals.
OWN_CODES = frozenset(
    "gateway_switch_" + code
    for code in (
        "bindings_changed",
        "failed",
        "gateway_changed",
        "gateway_unexpected",
        "http_probe_invalid",
        "intent_missing",
        "interrupted_after_pointer",
        "journal_changed",
        "journal_invalid",
        "journal_required",
        "pointer_changed",
        "probe_unresolved",
        "product_state_invalid",
        "receipt_unmatched",
    )
)
ERROR_CODES = OWN_CODES | switch.ERROR_CODES


class RecoveryError(switch.SwitchError):
    """Closed recovery failures; the journal stays until one succeeds."""


def _require(condition, code):
    if not condition:
        raise RecoveryError("gateway_switch_" + code)


def _same(left, right, code="journal_changed"):
    _require(private_io.canonical(left) == private_io.canonical(right), code)


def recover_switch(
    config,
    store,
    revision,
    catalog_plan,
    *,
    action,
    repo_root,
    interrupted=None,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
    http_probe=None,
):
    """Resume or abort the interrupted switch once; never retry.

    :param action: ``"resume"`` routes the release the switch was routing
        to; ``"abort"`` routes the release it routed from.
    :param interrupted: the receipt ``close_interrupted`` closed, if any.
    """
    with _closed():
        _require(
            isinstance(config, ProductConfig)
            and isinstance(store, StateStore)
            and store.root == config.state_root
            and os.geteuid() != 0
            and action in ACTIONS,
            "product_state_invalid",
        )
        deadline = time.monotonic() + activation.TOTAL_SECONDS
        _require(bindings.JOURNAL in os.listdir(store.fd), "journal_required")
        with switch.check(switch.SwitchCheck.CATALOG), ExitStack() as locks:
            context = execution.load_context(
                config,
                catalog_plan,
                repo_root=Path(repo_root),
                runner=catalog_runner,
            )
            locks.enter_context(execution.operation_lock(context))
            return _Recovery(
                config,
                store,
                revision,
                context,
                Path(repo_root),
                deadline,
                source_runner,
                action,
                interrupted,
            ).recover(
                docker_runner,
                gpu_runner,
                probe_runtime.verify_gateway_from_image
                if http_probe is None
                else http_probe,
            )


def target_release(store, action):
    """The release ``action`` routes from the open journal, or None.

    :return: its ``release_project`` and ``revision``.
    """
    with _closed():
        if bindings.JOURNAL not in os.listdir(store.fd):
            return None
        journal_fd = private_io.open_child_directory(
            store.fd, bindings.JOURNAL
        )
        try:
            *_records, origin, destination = _journal(
                store, journal_fd, action
            )
        finally:
            os.close(journal_fd)
        return destination if action == "resume" else origin


def close_interrupted(store, action, revision):
    """Close the receipt of a run killed while the journal was open.

    Its receipt stays ``started`` and blocks every operation. The caller
    holds the product lock, which that run held until it ended, so it is
    over; a run still going makes the lock refuse first. The receipt closes
    as failed only when it is the one started receipt, a ``switch-gateway``
    run from either checkout the journal names (the switch or an earlier
    resume or abort), and the pointer is still the one the switch started
    from, so the run published nothing. The current operator checkout may
    also have started the interrupted operation.

    :return: the closed receipt's name, or None when none is started.
    """
    with _closed():
        journal_open = bindings.JOURNAL in os.listdir(store.fd)
        with switch.check(switch.SwitchCheck.RECEIPT):
            started = started_receipts(store, repair_switch=journal_open)
        if not started:
            return None
        _require(journal_open, "journal_required")
        journal_fd = private_io.open_child_directory(
            store.fd, bindings.JOURNAL
        )
        try:
            _names, records, pointer, origin, destination = _journal(
                store, journal_fd, action
            )
        finally:
            os.close(journal_fd)
        (name, value), *others = started.items()
        _require(
            not others
            and value["operation"] == "switch-gateway"
            and value["source_revision"]
            in {origin["revision"], destination["revision"], revision},
            "receipt_unmatched",
        )
        intent = records.get("intent.json")
        # A failed routing receipt says the pointer did not change.
        _require(
            intent is None
            or intent["pointer_sha256"] == execution.digest_record(pointer),
            "interrupted_after_pointer",
        )
        with switch.check(switch.SwitchCheck.RECEIPT):
            close_receipt(store, name, value)
        return name


@contextmanager
def _closed():
    """Report closed codes only; anything else is ``gateway_switch_failed``."""
    try:
        yield
    except RecoveryError as error:
        if error.check is None:
            error.check = switch.SwitchCheck.RECOVERY
        raise
    except (
        switch.SwitchError,
        activation.GatewayActivationError,
        gateway.GatewayError,
        release_peer.PeerError,
        release.ReleaseError,
        probe_runtime.GatewayProbeRuntimeError,
    ) as error:
        code = error.args[0] if len(error.args) == 1 else None
        if type(code) is not str or code not in ERROR_CODES:
            code = "gateway_switch_failed"
        at = getattr(error, "check", None) or switch.SwitchCheck.RECOVERY
        raise RecoveryError(code, at=at) from None
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
        OverflowError,
        subprocess.SubprocessError,
    ):
        raise RecoveryError(
            "gateway_switch_failed", at=switch.SwitchCheck.RECOVERY
        ) from None


def _discard_record_temps(parent, records, code):
    """Discard interrupted writes and publication aliases under lock."""
    names = set(os.listdir(parent))
    temps = {name for name in names if private_io.RECORD_TEMP.fullmatch(name)}
    for name in temps:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        _require(
            stat.S_ISREG(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_uid == os.geteuid(),
            code,
        )
        _require(
            info.st_nlink == 1
            or info.st_nlink == 2
            and any(
                os.path.samestat(
                    info, os.stat(record, dir_fd=parent, follow_symlinks=False)
                )
                for record in records & names
            ),
            code,
        )
    for name in temps:
        os.unlink(name, dir_fd=parent)
    if temps:
        os.fsync(parent)
    return names - temps


def _journal(store, journal_fd, action):
    """The journal's entries and files, the pointer and both releases.

    :return: ``(names, records, pointer, origin, destination)``, where
        ``origin`` is the release the switch routed from (A).
    """
    names = _discard_record_temps(journal_fd, JOURNAL_FILES, "journal_invalid")
    _require(
        all(
            name in JOURNAL_ENTRIES or ASIDE.fullmatch(name) for name in names
        ),
        "journal_invalid",
    )
    records = {
        name: image_build._record(journal_fd, name)
        for name in names & (JOURNAL_FILES | {bindings.PREVIOUS})
    }
    pointer = release_peer.read_pointer(store)
    _require(pointer is not None, "pointer_changed")
    intent = records.get("intent.json")
    if intent is None:
        _check_unpublished_intent(journal_fd, names, pointer, action)
        destination = bindings.standby_release(store)
        _require(destination is not None, "bindings_changed")
        origin = {key: pointer[key] for key in ("release_project", "revision")}
        return names, records, pointer, origin, destination
    _require(
        type(intent) is dict
        and set(intent) == INTENT_FIELDS
        and intent["status"] == "switch_started",
        "journal_invalid",
    )
    # The recorded drain is historical. Recovery uses the current limit.
    origin, destination = (
        {
            "release_project": intent[side + "_release_project"],
            "revision": intent[side + "_revision"],
        }
        for side in ("from", "to")
    )
    return names, records, pointer, origin, destination


def _check_unpublished_intent(journal_fd, names, pointer, action):
    """Accept an early abort and the layout an older abort could leave."""
    if not names:
        _require(action == "abort", "intent_missing")
        return
    # Before intent publication the switch cannot exchange the bindings.
    # Older recovery could start one abort before requiring the intent.
    _require(
        "recovery-1" in names
        and names <= {"recovery-1", "activation", "active.conf"}
        and ("active.conf" not in names or "activation" in names),
        "journal_invalid",
    )
    with ExitStack() as opened:
        aside = private_io.open_child_directory(journal_fd, "recovery-1")
        opened.callback(os.close, aside)
        aside_names = _discard_record_temps(
            aside, {"recovery.json", "removed.json"}, "journal_invalid"
        )
        _require(
            aside_names <= {"recovery.json", "removed.json"}, "journal_invalid"
        )
        if "recovery.json" not in aside_names:
            _require(
                not aside_names and names == {"recovery-1"}, "journal_invalid"
            )
            _require(action == "abort", "intent_missing")
            return
        run = image_build._record(aside, "recovery.json")
        _require(
            type(run) is dict
            and type(run.get("schema_version")) is int
            and run["schema_version"] == 1
            and (run.get("status"), run.get("action"))
            == ("recovery_started", "abort"),
            "journal_invalid",
        )
        if "activation" in names:
            archived = private_io.open_child_directory(
                journal_fd, "activation"
            )
            opened.callback(os.close, archived)
            complete = image_build._record(archived, "complete.json")
            _require(
                execution.digest_record(complete)
                == pointer["activation_complete_sha256"],
                "interrupted_after_pointer",
            )
        _require(
            all(
                run.get(key) == pointer[key]
                for key in ("release_project", "revision")
            ),
            "journal_invalid",
        )


class _Recovery(switch._Switch):
    """The switch's steps, started from whatever state the journal shows.

    ``target`` is the release to route and ``other`` the one that stays as
    standby; ``origin`` (A) and ``destination`` (B) keep the switch's own
    direction. The base class's ``target_*`` and ``routed_*`` descriptors
    hold the target's and the other release's bindings.
    """

    def __init__(self, config, store, revision, context, repo, *rest):
        deadline, source_runner, self.action, self.interrupted = rest
        # The preparation and pointer are read from the journal's state.
        super().__init__(
            config,
            store,
            revision,
            context,
            repo,
            None,
            None,
            deadline,
            source_runner,
        )
        self.aside_fd = None
        self.aside_records = {}

    # Records -------------------------------------------------------------

    def _read_journal(self, state):
        """The journal, with the pointer the switch started from."""
        self.journal_fd = private_io.open_child_directory(
            self.store.fd, bindings.JOURNAL
        )
        state.callback(os.close, self.journal_fd)
        (
            names,
            self.journal_records,
            self.pointer,
            self.origin,
            self.destination,
        ) = _journal(self.store, self.journal_fd, self.action)
        self.intent = self.journal_records.get("intent.json")
        if self.intent is not None:
            _same(
                self.intent["pointer_sha256"],
                execution.digest_record(self.pointer),
                "pointer_changed",
            )
        self.target, self.other = (
            (self.destination, self.origin)
            if self.action == "resume"
            else (self.origin, self.destination)
        )
        self.revision = self.target["revision"]
        if self.revision != self.operator_revision:
            self.context = {**self.context, "client_revision": self.revision}
        self.layout = switch._Layout(None)
        self.layout.journal = names

    def _binding_places(self):
        places = {bindings.ROUTED, bindings.STANDBY} & set(
            os.listdir(self.store.fd)
        )
        if switch.SWAP_BINDING in self.layout.journal:
            places.add(switch.SWAP_BINDING)
        _require(len(places) == 2, "bindings_changed")
        releases = {
            self._binding_record(place, "intent.json").get(
                "release_project"
            ): place
            for place in places
        }
        _require(
            set(releases)
            == {
                self.origin["release_project"],
                self.destination["release_project"],
            },
            "bindings_changed",
        )
        if self.intent is None:
            _require(
                releases[self.origin["release_project"]] == bindings.ROUTED,
                "bindings_changed",
            )
        return releases

    def _binding_record(self, place, name):
        parent, _path = self._binding_location(place)
        descriptor = private_io.open_child_directory(parent, place)
        try:
            _discard_record_temps(
                descriptor, {bindings.PREVIOUS}, "bindings_changed"
            )
            return image_build._record(descriptor, name)
        finally:
            os.close(descriptor)

    def _read_bindings(self, state):
        """Both bindings, possibly with one in the swap directory."""
        self.places = self._binding_places()
        target_at = self.places[self.target["release_project"]]
        other_at = self.places[self.other["release_project"]]
        self.prepared = self._binding_record(target_at, "prepared.json")
        _require(
            self.prepared.get("revision") == self.revision
            and self.prepared.get("release_project")
            == self.target["release_project"]
            and self.prepared.get("status") == "gateway_prepared",
            "journal_changed",
        )
        target_previous = self._read_target(state, at=target_at)
        self._read_routed(
            state, at=other_at, project=self.other["release_project"]
        )
        self.routed_compose = image_build._record(
            self.routed_fd, "compose.json"
        )
        _same(
            execution.digest_record(self.routed_compose),
            self.routed_prepared.get("compose_sha256"),
        )
        other_previous = None
        if bindings.PREVIOUS in os.listdir(self.routed_fd):
            other_previous = image_build._record(
                self.routed_fd, bindings.PREVIOUS
            )
        self._read_layout(target_at, other_at, target_previous, other_previous)
        self._read_origin()
        self._read_previous(target_previous, other_previous)

    def _read_layout(self, target_at, other_at, target_previous, previous):
        """What each binding holds now; only the routed one may hold more.

        A switch moves A's activation and route out before the bindings
        exchange places, and starts B's activation only after.
        """
        layout = self.layout
        layout.target_at, layout.routed_at = target_at, other_at
        layout.target = set(os.listdir(self.target_fd))
        layout.target_previous = target_previous
        layout.routed = set(os.listdir(self.routed_fd))
        layout.routed_routes = _discard_record_temps(
            self.routed_routes_fd, {"active.conf"}, "bindings_changed"
        )
        layout.routed_previous = previous
        target_routes = _discard_record_temps(
            self.target_routes_fd, {"active.conf"}, "bindings_changed"
        )
        allowed = gateway.FILES | {bindings.PREVIOUS}
        for place, names, routes in (
            (target_at, layout.target, target_routes),
            (other_at, layout.routed, layout.routed_routes),
        ):
            routed = place == bindings.ROUTED
            _require(
                gateway.FILES <= names
                and names <= allowed | ({"activation"} if routed else set())
                and gateway.ROUTES <= routes
                and routes
                <= gateway.ROUTES | ({"active.conf"} if routed else set()),
                "bindings_changed",
            )
        if "active.conf" in target_routes:
            self.routes["active"] = private_io.read_file(
                self.target_routes_fd,
                "active.conf",
                mode=0o600,
                max_bytes=gateway.MAX_ROUTE_BYTES,
            )

    def _binding(self, project):
        """``(binding_fd, routes_fd, prepared)`` of one release's binding."""
        if project == self.target["release_project"]:
            return (
                self.target_fd,
                self.target_routes_fd,
                self.preparation["prepared.json"],
            )
        return self.routed_fd, self.routed_routes_fd, self.routed_prepared

    def _routed_release(self):
        """The release whose binding is in the routed place now."""
        return next(
            (
                project
                for project, place in self.places.items()
                if place == bindings.ROUTED
            ),
            None,
        )

    def _read_origin(self):
        """A's activation and route behind the pointer, where they are now.

        The journal holds them once the switch, or an abort, moved them.
        """
        project = self.origin["release_project"]
        binding_fd, routes_fd, prepared = self._binding(project)
        in_place = "activation" not in self.layout.journal
        _require(
            not in_place or self.places[project] == bindings.ROUTED,
            "journal_changed",
        )
        parent = binding_fd if in_place else self.journal_fd
        records = private_io.open_child_directory(parent, "activation")
        try:
            complete = image_build._record(records, "complete.json")
        finally:
            os.close(records)
        _same(
            execution.digest_record(complete),
            self.pointer["activation_complete_sha256"],
        )
        _same(
            complete.get("prepared_sha256"),
            execution.digest_record(prepared),
        )
        proof = complete["proof"]
        self.origin_proof = proof
        self.ingress_id = proof["network_ids"][switch.INGRESS]
        private_name = composition.GATEWAY_PROJECT + "_private"
        self.private_network_id = proof["network_ids"].get(private_name)
        self.gateway_networks = {switch.INGRESS}
        if self.private_network_id is not None:
            self.gateway_networks.add(private_name)
        _require(type(self.ingress_id) is str, "journal_changed")
        self.origin_activation = complete if in_place else None
        if self.intent is not None:
            _same(
                self.intent["to_prepared_sha256"],
                execution.digest_record(
                    self._binding(self.destination["release_project"])[2]
                ),
            )
        route_in_place = "active.conf" not in self.layout.journal
        _require(
            not route_in_place or self.places[project] == bindings.ROUTED,
            "journal_changed",
        )
        route = private_io.read_file(
            routes_fd if route_in_place else self.journal_fd,
            "active.conf",
            mode=0o600,
            max_bytes=gateway.MAX_ROUTE_BYTES,
        )
        _same(hashlib.sha256(route).hexdigest(), complete.get("route_sha256"))
        self._read_epoch(route_in_place)

    def _read_epoch(self, route_in_place):
        """The activation the routed binding holds, besides A's own.

        :param route_in_place: whether A's route is still in A's binding.
        """
        self.epoch = None
        project = self._routed_release()
        if project is None:
            return
        binding_fd, routes_fd, prepared = self._binding(project)
        origin_place = project == self.origin["release_project"]
        if "activation" not in os.listdir(binding_fd) or (
            origin_place and self.origin_activation is not None
        ):
            return
        records = private_io.open_child_directory(binding_fd, "activation")
        try:
            names = _discard_record_temps(
                records,
                activation.ACTIVATION_FILES - {"probe"},
                "journal_changed",
            )
            _require(names <= activation.ACTIVATION_FILES, "journal_changed")
            values = {
                name: image_build._record(records, name)
                for name in names & {"intent.json", "created.json"}
            }
        finally:
            os.close(records)
        intent = values.get("intent.json")
        created = values.get("created.json")
        _require(
            intent is None
            and not names
            or type(intent) is dict
            and intent.get("release_project") == project
            and intent.get("prepared_sha256")
            == execution.digest_record(prepared)
            and (
                created is None
                or {key: created.get(key) for key in intent} == intent
                and type(created.get("proof")) is dict
            ),
            "journal_changed",
        )
        route = None
        if "active.conf" in os.listdir(routes_fd):
            route = private_io.read_file(
                routes_fd,
                "active.conf",
                mode=0o600,
                max_bytes=gateway.MAX_ROUTE_BYTES,
            )
        _require(
            route is None
            or route
            == activation.bootstrap_route(self.private_network_id is not None)
            or hashlib.sha256(route).hexdigest() == prepared["route_sha256"]
            or origin_place
            and route_in_place,
            "journal_changed",
        )
        self.epoch = {
            "release_project": project,
            "intent": intent,
            "created": created,
            "names": names,
            "route": route,
        }

    def _read_previous(self, target_previous, other_previous):
        """Check each previous record against the switch that left it.

        A's binding gets one once the bindings exchange; B's own, from the
        switch before, moves into the journal and back on abort.
        """
        origin = self.origin["release_project"]
        resume = self.action == "resume"
        mine, theirs = (
            (other_previous, target_previous)
            if resume
            else (target_previous, other_previous)
        )
        if mine is not None:
            _same(
                mine,
                self._previous_record(self._binding(origin)[2]),
            )
        earlier = self.journal_records.get(bindings.PREVIOUS)
        _require(earlier is None or theirs is None, "journal_changed")
        earlier = earlier or theirs
        destination = self.destination["release_project"]
        _require(
            earlier is None
            or earlier.get("release_project") == destination
            and earlier.get("prepared_sha256")
            == execution.digest_record(self._binding(destination)[2]),
            "journal_changed",
        )
        # Like the switch, B reads its own image build when it was the
        # previous release; A was routed before, so it always does.
        self.own_images = (
            earlier is not None
            or not resume
            or self.operator_revision != self.revision
        )

    # Docker --------------------------------------------------------------

    def _recorded_gateway(self, gateway_id):
        """``(gateway_id, routed_proof)`` the records expect, or None."""
        if self.origin_activation is not None:
            proof = self.origin_activation["proof"]
        elif self.epoch is not None and self.epoch["created"] is not None:
            proof = self.epoch["created"]["proof"]
        else:
            proof = self._archived_proof(gateway_id)
            if proof is None:
                return None
        return proof["container_ids"][gateway_runtime.ROLE], proof

    def _archived_proof(self, gateway_id):
        """Find the proof a keep attempt archived before publishing its own."""
        project = self._routed_release()
        if project is None:
            return None
        _binding_fd, routes_fd, prepared = self._binding(project)
        asides = [
            name for name in self.layout.journal if ASIDE.fullmatch(name)
        ]
        for name in sorted(
            asides,
            key=lambda name: int(name.removeprefix("recovery-")),
            reverse=True,
        ):
            proof = self._kept_proof(name, gateway_id, prepared)
            if proof is not None:
                route = private_io.read_file(
                    routes_fd,
                    "active.conf",
                    mode=0o600,
                    max_bytes=gateway.MAX_ROUTE_BYTES,
                )
                _require(
                    route
                    == activation.bootstrap_route(
                        self.private_network_id is not None
                    )
                    or hashlib.sha256(route).hexdigest()
                    == prepared["route_sha256"],
                    "journal_changed",
                )
                return proof
        return None

    def _kept_proof(self, aside, gateway_id, prepared):
        with ExitStack() as opened:
            try:
                fd = private_io.open_child_directory(self.journal_fd, aside)
                opened.callback(os.close, fd)
                _discard_record_temps(
                    fd, {"recovery.json", "removed.json"}, "journal_changed"
                )
                run = image_build._record(fd, "recovery.json")
                project = prepared["release_project"]
                if (
                    run.get("gateway"),
                    run.get("container_id"),
                    run.get("release_project"),
                ) != ("kept", gateway_id, project):
                    return None
                if (
                    project == self.origin["release_project"]
                    and self.origin_proof["container_ids"][
                        gateway_runtime.ROLE
                    ]
                    == gateway_id
                ):
                    return self.origin_proof
                archived = private_io.open_child_directory(fd, "activation")
                opened.callback(os.close, archived)
                created = image_build._record(archived, "created.json")
            except FileNotFoundError:
                return None
        proof = created["proof"]
        _require(
            created.get("release_project") == project
            and created.get("prepared_sha256")
            == execution.digest_record(prepared)
            and proof["container_ids"][gateway_runtime.ROLE] == gateway_id,
            "journal_changed",
        )
        return proof

    def _gateway_now(self, docker):
        """The gateway container now, whether it is running and its proof.

        A container no record names is accepted only where the switch may
        have started it before recording it: the routed binding has an
        activation compose file and the bootstrap route.
        """
        ids, networks = runtime_docker.project_inventory(
            docker, composition.GATEWAY_PROJECT
        )
        _require(
            networks == self.gateway_networks and len(ids) <= 1,
            "gateway_unexpected",
        )
        if not ids:
            return None, False, None
        recorded = self._recorded_gateway(ids[0])
        if recorded is None or recorded[0] != ids[0]:
            epoch = self.epoch
            _require(
                epoch is not None
                and epoch["created"] is None
                and "compose.json" in epoch["names"]
                and epoch["route"]
                == activation.bootstrap_route(
                    self.private_network_id is not None
                ),
                "gateway_unexpected",
            )
            return ids[0], False, None
        rows = image_build._json(docker.call(["inspect", ids[0]]))
        _require(
            type(rows) is list
            and len(rows) == 1
            and type(rows[0]) is dict
            and rows[0].get("Id") == ids[0]
            and type(rows[0].get("State")) is dict,
            "gateway_unexpected",
        )
        return ids[0], rows[0]["State"].get("Running") is True, recorded

    def _probe_resolved(self, docker):
        """A failed search probe's helper container must be gone.

        The probe never removes uncertain work, so its helper may outlive a
        failure; a new probe would share the host with it.
        """
        epoch = self.epoch
        if epoch is None or "probe" not in epoch["names"]:
            return
        _require(epoch["intent"] is not None, "journal_changed")
        run_id = epoch["intent"]["probe_run_id"]
        try:
            probe_runtime._verify_absence(
                docker.call,
                {"container_name": "depositar-ai-gateway-probe-" + run_id},
                None,
                run_id,
            )
        except probe_runtime.GatewayProbeRuntimeError:
            raise RecoveryError("gateway_switch_probe_unresolved") from None

    def _remove_stale(self, state, docker, gateway_id):
        """Remove a gateway container that serves nothing."""
        self._open_aside(state, "started", gateway_id)
        docker.call(["rm", "--force", gateway_id], timeout=60)
        _require(
            runtime_docker.project_inventory(
                docker, composition.GATEWAY_PROJECT
            )
            == ([], self.gateway_networks),
            "gateway_unexpected",
        )
        self._aside_record(
            "removed.json",
            {
                "schema_version": 1,
                "status": "gateway_removed",
                "container_id": gateway_id,
            },
        )

    def _other_peer(self, state, runtime, auth, routed=None):
        """The release that stays, from its own records.

        :param routed: its recorded proof while its gateway still serves.
        """
        return release_peer.load_recorded(
            self.config,
            self.store,
            runtime.docker,
            self.other,
            (self.routed_compose, self.routed_prepared),
            routed,
            identity=self._peer_identity(),
            source_plan=auth.source_plan,
            render=runtime.render,
            catalogs=release_peer.catalogs(
                self.config, state, runtime.docker, self.context
            ),
        )

    def _release_proof(self):
        """This release's proof without a gateway, as it completed."""
        return {key: self.completed[key] for key in release_peer.RELEASE_PROOF}

    # Set-aside records ---------------------------------------------------

    def _publish_recovery_intent(self):
        """Seal an inferred early-abort intent before moving any binding."""
        if self.intent is not None:
            return
        _fd, _routes, prepared = self._binding(
            self.destination["release_project"]
        )
        intent = {
            "schema_version": 1,
            "status": "switch_started",
            "pointer_sha256": execution.digest_record(self.pointer),
            "from_release_project": self.origin["release_project"],
            "from_revision": self.origin["revision"],
            "to_release_project": self.destination["release_project"],
            "to_revision": self.destination["revision"],
            "to_prepared_sha256": execution.digest_record(prepared),
            "drain_seconds": switch.DRAIN_SECONDS,
        }
        self.journal("intent.json", intent)
        self.intent = intent

    def _open_aside(self, state, mode, gateway_id):
        """Open ``recovery-N/`` and record this run before any change."""
        if self.aside_fd is not None:
            return
        numbers = [
            int(match[1])
            for match in map(ASIDE.fullmatch, self.layout.journal)
            if match
        ]
        self.aside = "recovery-%d" % (1 + max(numbers, default=0))
        self.state_check()
        self.aside_fd = private_io.open_child_directory(
            self.journal_fd, self.aside, create=True
        )
        state.callback(os.close, self.aside_fd)
        self.layout.journal.add(self.aside)
        self.aside_names = set()
        self._aside_record(
            "recovery.json",
            {
                "schema_version": 1,
                "status": "recovery_started",
                "action": self.action,
                "release_project": self.target["release_project"],
                "revision": self.revision,
                "gateway": mode,
                "container_id": gateway_id,
                "interrupted_receipt": self.interrupted,
            },
        )

    def _aside_record(self, name, value):
        self.state_check()
        private_io.write_json(
            self.aside_fd,
            name,
            value,
            max_bytes=image_build.MAX_RECORD_BYTES,
        )
        self.aside_records[name] = value
        self.aside_names.add(name)

    def state_check(self):
        super().state_check()
        if self.aside_fd is None:
            return
        private_io.verify_directory(
            self.aside_fd, self.root / bindings.JOURNAL / self.aside
        )
        _require(
            set(os.listdir(self.aside_fd)) == self.aside_names,
            "journal_changed",
        )
        for name, value in self.aside_records.items():
            _same(image_build._record(self.aside_fd, name), value)

    def _set_aside(self, keep_route):
        """Move the routed binding's activation, and its route unless kept.

        A's own activation and route go where the switch puts them; any
        later attempt goes into ``recovery-N/``.
        """
        layout = self.layout
        project = self._routed_release()
        if project is None:
            return
        binding_fd, routes_fd, _prepared = self._binding(project)
        origin = project == self.origin["release_project"]
        is_target = project == self.target["release_project"]
        names = layout.target if is_target else layout.routed
        for name, source_fd, moved in (
            ("activation", binding_fd, "activation" in names),
            (
                "active.conf",
                routes_fd,
                not keep_route and "active.conf" in os.listdir(routes_fd),
            ),
        ):
            if not moved:
                continue
            if origin and name not in layout.journal:
                self._move(source_fd, name, self.journal_fd, name)
                layout.journal.add(name)
            else:
                self._move(source_fd, name, self.aside_fd, name)
                self.aside_names.add(name)
        names.discard("activation")
        if keep_route:
            return
        if is_target:
            self.routes["active"] = None
        else:
            layout.routed_routes = set(gateway.ROUTES)

    def _arrange(self):
        """Give the target's binding the routed place."""
        self._arrange_bindings()
        if self.action == "resume":
            self._resume_previous()
        else:
            self._abort_previous()
        self.state_check()

    def _resume_previous(self):
        """B's earlier previous record leaves; A's binding becomes previous."""
        layout = self.layout
        if layout.target_previous is not None:
            self._move(
                self.target_fd,
                bindings.PREVIOUS,
                self.journal_fd,
                bindings.PREVIOUS,
            )
            layout.journal.add(bindings.PREVIOUS)
            self.journal_records[bindings.PREVIOUS] = layout.target_previous
            layout.target -= {bindings.PREVIOUS}
            layout.target_previous = None
        if layout.routed_previous is None:
            previous = self._previous_record(self.routed_prepared)
            private_io.write_json(
                self.routed_fd,
                bindings.PREVIOUS,
                previous,
                max_bytes=image_build.MAX_RECORD_BYTES,
            )
            layout.routed |= {bindings.PREVIOUS}
            layout.routed_previous = previous

    def _abort_previous(self):
        """A's previous record is set aside; B's earlier one returns."""
        layout = self.layout
        if layout.target_previous is not None:
            self._move(
                self.target_fd,
                bindings.PREVIOUS,
                self.aside_fd,
                bindings.PREVIOUS,
            )
            self.aside_names.add(bindings.PREVIOUS)
            layout.target -= {bindings.PREVIOUS}
            layout.target_previous = None
        earlier = self.journal_records.pop(bindings.PREVIOUS, None)
        if earlier is not None:
            self._move(
                self.journal_fd,
                bindings.PREVIOUS,
                self.routed_fd,
                bindings.PREVIOUS,
            )
            layout.journal.discard(bindings.PREVIOUS)
            layout.routed |= {bindings.PREVIOUS}
            layout.routed_previous = earlier

    # The recovery --------------------------------------------------------

    def recover(self, docker_runner, gpu_runner, http_probe):
        _require(callable(http_probe), "http_probe_invalid")
        with ExitStack() as state:
            self._read_journal(state)
            self._read_bindings(state)
            self.state_check()
            with switch.check(switch.SwitchCheck.AUTHORITY):
                auth = self._authorities(own_images=self.own_images)
            with switch.check(switch.SwitchCheck.GATEWAY_PLAN):
                plan = self._gateway_plan(auth)
            with ExitStack() as transport:
                result = self._recover(
                    state,
                    transport,
                    auth,
                    plan,
                    docker_runner,
                    gpu_runner,
                    http_probe,
                )
            with switch.check(switch.SwitchCheck.FINISH):
                return self._finish(
                    auth,
                    *result,
                    self.other["release_project"],
                    {
                        "recovery": self.action,
                        "interrupted_receipt": self.interrupted,
                    },
                )

    def _mode(self, gateway_id, running):
        """How the target will serve, given the gateway found."""
        if gateway_id is None or not running:
            return "started"
        if self._routed_release() == self.target["release_project"]:
            return "kept"
        return "replaced"

    def _recover(
        self,
        state,
        transport,
        auth,
        plan,
        docker_runner,
        gpu_runner,
        http_probe,
    ):
        proof, native, gateway_compose = plan
        with switch.check(switch.SwitchCheck.PUBLIC_ENTRY):
            activation._require(
                self.gateway_networks
                == composition.owned_gateway_networks(native),
                "public_contract_changed",
            )
        with switch.check(switch.SwitchCheck.RUNTIME):
            runtime = self._open(transport, auth, docker_runner)
        docker = runtime.docker
        with switch.check(switch.SwitchCheck.RECOVERY_GATEWAY):
            gateway_id, running, recorded = self._gateway_now(docker)
            mode = self._mode(gateway_id, running)
        with switch.check(switch.SwitchCheck.RECOVERY_PROBE):
            self._probe_resolved(docker)
        with switch.check(switch.SwitchCheck.PEER):
            other = self._other_peer(
                state,
                runtime,
                auth,
                recorded[1] if mode == "replaced" else None,
            )
        with switch.check(switch.SwitchCheck.HOST):
            built, host = self._verify_recovery_host(
                runtime,
                auth,
                plan,
                gpu_runner,
                gateway_id,
                mode,
                recorded,
                other,
            )
        verify_authority = self._checker(runtime, auth, built)
        with switch.check(switch.SwitchCheck.RECHECK):
            verify_authority()
        if mode != "kept":
            with switch.check(switch.SwitchCheck.COMPOSE):
                self._validate_compose(docker, native)
        self.state_check()
        with switch.check(switch.SwitchCheck.BUDGET):
            self._require_budget(docker)
        with switch.check(switch.SwitchCheck.INTENT):
            identity = self._identity(auth, native, self._release_proof())
            self._publish_recovery_intent()
            self._open_aside(state, mode, gateway_id)
        routed = self._continue_switch(
            state,
            runtime,
            (identity, native, gateway_compose),
            (built, proof),
            (gateway_id, mode, host, other),
        )
        with switch.check(switch.SwitchCheck.ACCEPTANCE):
            self._routed(identity)
            acceptance = self._acceptance(
                state,
                runtime,
                auth,
                identity,
                routed,
                verify_authority,
                gpu_runner,
                http_probe,
            )
            transport.close()
        return identity, routed.last[1], acceptance

    def _verify_recovery_host(
        self,
        runtime,
        auth,
        plan,
        gpu_runner,
        gateway_id,
        mode,
        recorded,
        other,
    ):
        proof, native, gateway_compose = plan
        if mode == "kept":
            built, host = self._verified_host(
                runtime,
                auth,
                proof,
                gpu_runner,
                lambda built: activation._RoutedHost(
                    *runtime.host_args,
                    gateway_compose=gateway_compose,
                    gateway_image=built,
                    gateway_proof=proof,
                    gateway_id=gateway_id,
                    ingress_id=self.ingress_id,
                    private_network_id=self.private_network_id,
                    release_proof=self._release_proof(),
                    peer=other,
                ),
                native_gateway=native,
                private=False,
            )
            _same(host.last[1], recorded[1], "gateway_changed")
        else:
            built, host = self._verified_host(
                runtime,
                auth,
                proof,
                gpu_runner,
                lambda _built: release._Host(*runtime.host_args, peer=other),
                native_gateway=native,
            )
        return built, host

    def _continue_switch(self, state, runtime, plans, images, current):
        identity, native, gateway_compose = plans
        built, proof = images
        gateway_id, mode, host, other = current
        docker = runtime.docker
        if mode == "started" and gateway_id is not None:
            with switch.check(switch.SwitchCheck.STOP):
                self._remove_stale(state, docker, gateway_id)
        if mode == "kept":
            with switch.check(switch.SwitchCheck.EXCHANGE):
                self._set_aside(keep_route=True)
            with switch.check(switch.SwitchCheck.RECOVERY_EPOCH):
                self._begin_epoch(state, identity, native)
            with switch.check(switch.SwitchCheck.ROUTE):
                self._serve(
                    docker,
                    gateway_id,
                    host.last[1],
                    identity,
                    status="gateway_kept",
                )
            return host
        with self._outage():
            if mode == "replaced":
                with (
                    switch.check(switch.SwitchCheck.STOP),
                    phase_timer.phase("gateway_outage_stop"),
                ):
                    switch._drain(docker, gateway_id, self.gateway_networks)
                    self._aside_record(
                        "removed.json",
                        {
                            "schema_version": 1,
                            "status": "gateway_removed",
                            "container_id": gateway_id,
                        },
                    )
            with (
                switch.check(switch.SwitchCheck.EXCHANGE),
                phase_timer.phase("gateway_outage_exchange"),
            ):
                self._set_aside(keep_route=False)
                self._arrange()
            return self._start(
                state,
                runtime,
                (identity, native, gateway_compose),
                (built, proof, self._release_proof()),
                other.unrouted(),
                self.ingress_id,
                private_network_id=self.private_network_id,
            )
