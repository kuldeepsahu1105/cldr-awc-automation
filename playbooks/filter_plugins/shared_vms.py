"""Expand shared VM definitions into individually managed instances."""

from ansible.errors import AnsibleFilterError


def expand_shared_vms(value):
    if not isinstance(value, list):
        raise AnsibleFilterError("shared_vms must be a list.")
    expanded = []
    for entry in value:
        if not isinstance(entry, dict):
            raise AnsibleFilterError("Each shared VM definition must be a mapping.")
        enabled, count = entry.get("enabled", True), entry.get("count", 1)
        if not isinstance(enabled, bool) or isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 50:
            raise AnsibleFilterError("VM enabled must be boolean and count must be an integer from 1 to 50.")
        if not enabled:
            continue
        if not isinstance(entry.get("name"), str) or not entry["name"]:
            raise AnsibleFilterError("Each enabled VM must have a name.")
        for index in range(1, count + 1):
            vm = dict(entry)
            if count > 1:
                vm["name"] = "%s-%d" % (entry["name"], index)
            expanded.append(vm)
    return expanded


def shared_vm_validation_view(value):
    fields = ("name", "flavor_name", "expected_flavor_id", "image", "image_binding_id",
              "expected_image_name", "volume_size", "expected_volume_size", "groups", "ssh_user")
    return [{field: vm[field] for field in fields if field in vm} for vm in value]


class FilterModule:
    def filters(self):
        return {"shared_expand_vms": expand_shared_vms, "shared_vm_validation_view": shared_vm_validation_view}
