"""Pure private Stage JSON boundary: no database, native engine or Console schema imports."""

PROOF_FIELD = "omniduplex_stage_io_proof"
CONTENT_FIELD = "omniduplex_stage_io"
PROOF_DOMAIN = b"omniduplex-stage-io-v1\0"

def has_private(value):
    if isinstance(value, dict):
        return any(k in (PROOF_FIELD, CONTENT_FIELD) or has_private(v) for k, v in value.items())
    if isinstance(value, list):
        return any(has_private(v) for v in value)
    return False


def strip_private(value):
    """Unexpected placements are removed too, but never collected."""
    if isinstance(value, dict):
        for key in list(value):
            if key in (PROOF_FIELD, CONTENT_FIELD):
                value.pop(key)
            else:
                strip_private(value[key])
    elif isinstance(value, list):
        for entry in value:
            strip_private(entry)


def extract_private(event):
    """Return only canonical upstream snapshots; erase all private markers."""
    snapshots = []
    for container in (event, event.get("response"), event.get("item")):
        metadata = container.get("metadata") if isinstance(container, dict) else None
        namespace = metadata.get("vllm_omni") if isinstance(metadata, dict) else None
        value = namespace.get(CONTENT_FIELD) if isinstance(namespace, dict) else None
        if isinstance(value, list) and len(value) <= 5:
            snapshots.extend(value)
    strip_private(event)
    return snapshots
