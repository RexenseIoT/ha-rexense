export function deviceState(device, connected) {
  if (!connected) return "unavailable";
  return ["online", "offline"].includes(device.state)
    ? device.state
    : "unknown";
}

export function filterDevices(devices, query, status, connected) {
  const needle = query.trim().toLocaleLowerCase();
  const address = /^[0-9a-f:\s-]+$/i.test(needle)
    ? needle.replace(/[:\s-]/g, "")
    : "";
  return devices.filter((device) => {
    const state = deviceState(device, connected);
    if (status === "online" && state !== "online") return false;
    if (status === "offline" && !["offline", "unavailable"].includes(state))
      return false;
    if (status === "unknown" && state !== "unknown") return false;
    if (status === "no_entities" && device.entities.length) return false;
    const text = [
      device.name,
      device.model,
      device.mac,
      device.mfg_name,
      device.area,
      ...device.endpoints.flatMap((endpoint) => [
        endpoint.lalias,
        endpoint.type,
      ]),
      ...device.entities.flatMap((entity) => [entity.name, entity.entity_id]),
    ]
      .join(" ")
      .toLocaleLowerCase();
    return (
      !needle ||
      text.includes(needle) ||
      (address &&
        device.mac.toLowerCase().replace(/[:-]/g, "").includes(address))
    );
  });
}
