export function requiresVideoInput(capabilities) {
  return capabilities?.required_input_modalities?.includes("video") === true;
}

export function videoFields(cameraReady, captureFrame) {
  return cameraReady ? { video_frames: [captureFrame()] } : {};
}

export const microphoneOptions = ["echoCancellation", "noiseSuppression", "autoGainControl"];

// Missing settings are unknown, not false: browsers may ignore ideal constraints.
export function audioProcessingStatus(requested, supported = {}, settings = null) {
  return Object.fromEntries(microphoneOptions.map(id => [id, {
    requested: Boolean(requested[id]),
    supported: supported[id] === true,
    actual: typeof settings?.[id] === "boolean" ? settings[id] : null,
  }]));
}
