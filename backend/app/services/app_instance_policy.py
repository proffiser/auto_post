"""Placement rules shared by inventory, precheck and resource counters."""

TIKTOK_PACKAGES = {"com.zhiliaoapp.musically", "com.ss.android.ugc.trill"}
ROLES = {"CONTROL", "PRODUCTION", "TEST", "RECOVERY", "SPARE"}


def original_instance(slot):
    return (
        getattr(slot, "instance_type", None) == "ORIGINAL"
        or slot.android_user_id == 0 and slot.package_name in TIKTOK_PACKAGES
    )


def production_instance(slot):
    return (
        not original_instance(slot)
        and slot.role == "PRODUCTION"
        and slot.status not in {"DISCOVERED_UNMANAGED", "QUARANTINED", "DISABLED", "ERROR"}
    )


def free_instance(slot):
    if slot.assigned_account_id:
        return False
    if slot.platform != "tiktok":
        return slot.status == "FREE"
    return production_instance(slot) and slot.status in {"FREE", "FREE_CLEAN"}
