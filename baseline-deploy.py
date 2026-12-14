import argparse
import ipaddress
import time

from nornir import InitNornir
from nornir.core.task import Task, Result
from nornir_jinja2.plugins.tasks import template_file
from nornir_netmiko.tasks import netmiko_send_config, netmiko_save_config
from nornir.core.filter import F
from nornir_utils.plugins.functions import print_result


def network(ip):
    # 10.0.12.1/30 -> 10.0.12.0/30
    return str(ipaddress.ip_interface(ip).network)


def deploy(task: Task) -> Result:
    # pick the template from platform and role, e.g. eos-router.j2
    template = f"{task.host.platform}-{task.host['role']}.j2"

    r = task.run(
        task=template_file,
        name="Render " + template,
        template=template,
        path="templates",
        jinja_filters={"network": network},
    )
    lines = [line for line in r.result.splitlines() if line.strip()]

    task.run(task=netmiko_send_config, name="Push config", config_commands=lines)
    # save on cEOS so startup-config matches running (NAPALM rollback uses it)
    if task.host.platform == "eos":
        task.run(task=netmiko_save_config, name="Save config")
    return Result(host=task.host, result=f"deployed {template}")


parser = argparse.ArgumentParser()
parser.add_argument("--workers", type=int, default=10)
args = parser.parse_args()

nr = InitNornir(
    config_file="config.yaml",
    runner={"plugin": "threaded", "options": {"num_workers": args.workers}},
)

nr = nr.filter(F(groups__contains="routers") | F(groups__contains="switches"))

start = time.time()
result = nr.run(task=deploy, name="Deploy config")
elapsed = time.time() - start

print_result(result)
print(f"num_workers={args.workers}  time={elapsed:.2f} seconds")
print("Any failed:", result.failed)
print("Failed hosts:", list(result.failed_hosts.keys()))
