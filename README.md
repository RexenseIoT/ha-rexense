# Rexense integration for Home Assistant

Control compatible switches connected to a Rexense gateway over your local network. The integration uses `aiorexense` and does not require a cloud account or MQTT broker. It is a custom integration, not part of Home Assistant Core.

## Supported hardware

- Rexense RG5100 gateway running gateway software 4.0.0 or later, with local API `taxonomy_version` 3 or later.
- Paired TL0001 switches. The original Core PR tested an RG5100 on 4.0.0 and a TL0001 with firmware `20260630 17:12`. This release provides switches only; lighting, metering, sensors and discovery are not included.

## Install

After a release is available, use **Settings → Marketplace** (or HACS) to add this repository as a custom repository of type **Integration**. Install **Rexense**, restart Home Assistant, then choose **Settings → Devices & services → Add integration → Rexense**. The proposed minimum is Home Assistant 2026.11.3.

Pair the switch in the gateway before setup. Enter the gateway hostname or IP (not a URL), WebSocket port (default 8090), and an API key if required. Enable WSS when the gateway supports it; leave TLS certificate verification enabled for WSS unless your administrator has explicitly accepted the risk of disabling it.

## Update a rejected API key

If the gateway rejects its API key, open **Settings → Devices & services → Rexense** and choose **Reconfigure** under **Attention required** for that gateway. Enter the current API key, or leave it empty if you disabled gateway authentication. Home Assistant verifies the gateway identity and access to its devices before saving the key and reconnecting. You keep the same devices, entities and automation references.

If the key is rejected again, check it and retry in the same form. If the gateway identity has changed, restore the original gateway at the configured address and reload the integration to try again. The saved key stays unchanged in both cases.

## Rexense sidebar

After adding the first gateway, open **Rexense** in the Home Assistant sidebar as an administrator. You can also open the management panel from the Rexense integration under **Settings → Devices & services**. Select a gateway at the top when more than one is configured.

If Home Assistant starts while a configured gateway is offline, leave the entry configured and power the gateway back on. Home Assistant retries automatically. On a successful retry the existing switches become available and the open panel updates. The interval between attempts increases while the gateway stays offline.

- **Gateway information** shows firmware, network status and device counts. **Refresh** reads the latest information.
- **Subdevices** lists the gateway's inventory, including offline devices. Open a device to inspect endpoints, control its Home Assistant switches, or edit a logical endpoint's alias and area. Changes are read back from the gateway. Removing a device here unpairs it from the gateway and preserves its Home Assistant registry records.
- **Network diagnostics** displays the reported topology and link quality. A dotted membership line indicates that the gateway omitted the coordinator from a route.
- **Pair devices** opens a timed join window and shows the remaining time. It supports open joining, install codes and address allowlists. Newly reported compatible switches appear automatically.

### 中文使用说明

安装或升级插件后重启 Home Assistant。已有的网关和开关可继续使用。首次安装请先到 **设置 → 设备与服务 → 添加集成 → Rexense** 手动添加网关，再使用管理员账户打开左侧的 **Rexense**。也可以从集成条目的“配置”入口进入同一管理页。

管理页提供 **网关信息、子设备、网络诊断、设备配网** 四个页签。可以查看离线子设备、操作已接入的开关、编辑端点别名和区域，以及按时限开启或停止配网。网关上报后，新配对的兼容开关会自动出现在 Home Assistant。移除子设备需要确认，操作后设备需重新配网。

如果 HA 启动时网关离线，面板会显示“正在等待网关”。网关上电后，等 HA 下一次自动重试成功，原有开关和已打开的管理页就会恢复。离线时间较长时，自动重试的间隔也会变长。

如果网关拒绝了 API 密钥，请在 **设置 → 设备与服务 → Rexense** 中找到标有“需要注意”的网关，选择 **重新配置** 并输入当前密钥。如果网关已关闭认证，请留空提交。HA 会核对网关身份和设备读取权限，验证通过后自动重连，原设备、实体和自动化引用都会保留。密钥有误时可以直接重试。如果提示网关身份不符，请恢复原网关的地址，再重新加载集成并重试。验证失败时原密钥保持不变。

## What to expect

State comes from the gateway. A switch has an unknown state until the gateway reports it and becomes unavailable while disconnected. Reconnecting does not replay earlier control commands. To change the gateway address, remove and re-add the integration. Removal leaves devices paired and the gateway API key valid.

If upgrading from an older Rexense custom build, back up first and test on a copy: older builds can use different entity IDs, configuration fields or platforms. This version does not migrate those builds.

## Development

Run on Python 3.14.2 or newer: `python -m pip install -r requirements-test.txt`, then `python -m pytest -q`. The validation workflow also checks hassfest and HACS. Before a release, verify on a clean Home Assistant instance: setup, a real off/on command, physical-switch state reports, reload and reconnect after a controlled disconnect.

Run the panel's JavaScript tests with `node --test tests/*.test.mjs` using Node.js 22 or newer.

Adapted from [Core PR #188562](https://github.com/home-assistant/core/pull/188562); gateway protocol library: [aiorexense](https://github.com/RexenseIoT/aiorexense). Source is distributed under Apache-2.0; Rexense branding is not granted by the code license.

## Rexense brand assets

These assets identify the Rexense integration. The source-code license does not grant trademark rights.
