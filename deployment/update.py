import shlex
import time

from pyinfra import host, inventory
from pyinfra.api import Host, StringCommand
from pyinfra.facts import server as server_facts
from pyinfra.operations import apt, python, server

apt.update(name="Update apt cache", _sudo=True)
apt.dist_upgrade(name="apt dist-upgrade", _sudo=True)
apt.upgrade(name="apt upgrade --autoremove", auto_remove=True, _sudo=True)


def kubectl_on_control_plane(
    node: Host, arguments: list[str], ignore_errors: bool = False
) -> tuple[bool, str]:
    """
    Run kubectl on another etcd voter (over pyinfra's existing SSH connection),
    trying each in turn until one has a responsive API server.
    """
    candidates = [
        candidate
        for candidate in inventory.hosts.values()
        if candidate.name != node.name and candidate.data.get("etcd_voter", True)
    ]
    command = StringCommand(f"kubectl {shlex.join(arguments)}")
    last_output = ""

    for candidate in candidates:
        success, output = candidate.run_shell_command(
            command, print_output=True, _sudo=True
        )
        if success:
            return True, output.stdout or ""

        # a failure with a healthy API server is a real kubectl error, not a bad node
        ready, _ = candidate.run_shell_command(
            StringCommand("kubectl get --raw /readyz"), _sudo=True
        )
        last_output = output.stderr or output.stdout or ""
        if ready:
            break

    if ignore_errors:
        return False, last_output
    raise RuntimeError(f"kubectl {shlex.join(arguments)} failed: {last_output}")


def run_kubectl_on_control_plane(
    node: Host, arguments: list[str], ignore_errors: bool = False
) -> bool:
    return kubectl_on_control_plane(node, arguments, ignore_errors)[0]


def reboot_node() -> None:
    node_name = host.get_fact(server_facts.Hostname)
    control_plane = host

    # cordon the node
    run_kubectl_on_control_plane(control_plane, ["cordon", node_name])

    # DNS is a single replica, and draining would stop it before a new one is
    # running. Since the node is now cordoned, restarting the deployment surges
    # the replacement onto another node, and we wait for it to be ready first.
    _, dns_pods = kubectl_on_control_plane(
        control_plane,
        [
            "get",
            "pods",
            "-n",
            "technitium-dns",
            "-l",
            "app=technitium-dns",
            "--field-selector",
            f"spec.nodeName={node_name}",
            "-o",
            "name",
        ],
    )
    if dns_pods.strip():
        deployment = "deployment/technitium-dns-deployment"
        run_kubectl_on_control_plane(
            control_plane, ["rollout", "restart", "-n", "technitium-dns", deployment]
        )
        run_kubectl_on_control_plane(
            control_plane,
            ["rollout", "status", "-n", "technitium-dns", deployment, "--timeout=300s"],
        )

    # drain the node
    # without --disable-eviction, longhorn may make it wait forever.
    # ---
    # try without `--disable-eviction`, as this gives Longhorn
    # time to replicate the volume before rebooting
    run_kubectl_on_control_plane(
        control_plane,
        [
            "drain",
            "--delete-emptydir-data",
            "--v=2",
            "--ignore-daemonsets",
            node_name,
        ],
    )

    # reboot
    server.reboot(name="Reboot the server", interval=5, reboot_timeout=600, _sudo=True)

    run_kubectl_on_control_plane(
        control_plane,
        [
            "wait",
            "--for=condition=Ready",
            f"node/{node_name}",
            "--timeout=600s",
        ],
    )

    # uncordon the node
    max_retries = 10
    for attempt in range(1, max_retries + 1):
        if run_kubectl_on_control_plane(
            control_plane, ["uncordon", node_name], ignore_errors=True
        ):
            break

        time.sleep(attempt * 2)
    else:
        raise RuntimeError(
            f"Failed to uncordon node {node_name} after {max_retries} attempts"
        )


# check if server needs a reboot
result = server.shell(
    name="Check if server needs a reboot",
    commands="test -f /var/run/reboot-required",
    _ignore_errors=True,
)
python.call(
    name="Reboot the server",
    function=reboot_node,
    _serial=True,
    _if=result.did_succeed,
)
