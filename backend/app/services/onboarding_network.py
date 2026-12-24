"""Network scope is an adapter capability, never an inferred clone feature."""
from app.services.onboarding_geo import OnboardingError


def publication_network_unavailable(account):
    classification = getattr(account, "classification_json", None)
    hold = classification.get("network_hold") if isinstance(classification, dict) else None
    return isinstance(hold, dict) and hold.get("reason") == "DEVICE_PROXY_UNAVAILABLE"


def scope_error(device):
    # VMOS set_proxy configures the entire phone. A different Android user or
    # App Cloner identity does not create a separate network route.
    if getattr(device, "proxy_scope", "DEVICE") != "DEVICE":
        return "PROXY_SCOPE_UNSUPPORTED"
    return None


def validate_binding(device, slot, proxy):
    if error := scope_error(device):
        raise OnboardingError(error)
    if device.proxy_id != proxy.id or (
        slot.proxy_id is not None and slot.proxy_id != proxy.id
    ):
        raise OnboardingError("DEVICE_PROXY_BINDING_CHANGED")
