"""Check that a Pod has the time to end its answers before it stops."""

from .render import (
    GPU_MODELS,
)

DRAIN_ALLOWANCE_SECONDS = 130
SERVING = {
    "conversation-api",
    "web",
    "web-nginx",
}


def prestop_sleep(container):
    hook = container.get("lifecycle", {}).get("preStop", {})
    return hook.get("sleep", {}).get("seconds", 0)


def assert_pod_drains(test, pod):
    grace = pod.get("terminationGracePeriodSeconds", 0)
    for container in pod["containers"]:
        with test.subTest(container=container["name"]):
            delay = prestop_sleep(container)
            test.assertGreater(delay, 0, "native preStop sleep is required")
            test.assertGreater(grace, delay + DRAIN_ALLOWANCE_SECONDS)


def assert_rolling_deployment(test, spec):
    test.assertEqual(
        {
            "type": "RollingUpdate",
            "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0},
        },
        spec["strategy"],
    )
    pod = spec["template"]["spec"]
    assert_pod_drains(test, pod)
    for container in pod["containers"]:
        test.assertIn("readinessProbe", container)
    if pod["containers"][0]["name"] in {"web", "public-edge"}:
        delay = prestop_sleep(pod["containers"][0])
        test.assertGreaterEqual(spec.get("minReadySeconds", 0), delay)


def assert_no_host_port(test, pod):
    test.assertFalse(
        any(
            "hostPort" in port
            for container in pod["containers"] + pod.get("initContainers", [])
            for port in container.get("ports", [])
        )
    )


def drained_deployments(test, objects, *, with_listener=False):
    """Check strategy, drain, readiness and exclusive port ownership."""
    rolling, recreated = set(), set()
    recreate_names = GPU_MODELS | {"office-origin"}
    if not with_listener:
        recreate_names.add("public-edge")
    for row in objects:
        if row["kind"] != "Deployment":
            continue
        name, pod = row["metadata"]["name"], row["spec"]["template"]["spec"]
        strategy = row["spec"].get("strategy")
        with test.subTest(deployment=name):
            if name != "office-origin":
                assert_no_host_port(test, pod)
            if name in recreate_names:
                test.assertEqual({"type": "Recreate"}, strategy)
                test.assertNotIn("minReadySeconds", row["spec"])
                test.assertNotIn("terminationGracePeriodSeconds", pod)
                test.assertFalse(any(map(prestop_sleep, pod["containers"])))
                recreated.add(name)
            elif name in SERVING | {"public-edge"}:
                assert_rolling_deployment(test, row["spec"])
                rolling.add(name)
            else:
                test.assertIsNone(strategy)
                test.assertNotIn("terminationGracePeriodSeconds", pod)
                test.assertFalse(any(map(prestop_sleep, pod["containers"])))
    return rolling, recreated
