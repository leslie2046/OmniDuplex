export function requiresVideoInput(capabilities) {
  return capabilities?.required_input_modalities?.includes("video") === true;
}

export function videoFields(cameraReady, captureFrame) {
  return cameraReady ? { video_frames: [captureFrame()] } : {};
}
