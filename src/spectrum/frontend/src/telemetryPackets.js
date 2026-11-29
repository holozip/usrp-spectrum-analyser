export function telemetryTransmitterId(id) {
  return '0x' + id.toString(16).toUpperCase().padStart(6, '0');
}
