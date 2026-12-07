export function supportsAudioOnly(capabilities) {
  return Array.isArray(capabilities?.required_input_modalities) &&
    Array.isArray(capabilities?.optional_input_modalities) &&
    !capabilities.required_input_modalities.includes("video") &&
    [...capabilities.required_input_modalities, ...capabilities.optional_input_modalities].includes("audio");
}

export function videoFields({ cameraReady, audioOnlySupported, captureFrame }) {
  if (cameraReady || !audioOnlySupported) return { video_frames: [captureFrame()] };
  return {};
}
