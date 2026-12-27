# Tactula Home Assistant Integration

Version **0.3.0** (requires compatible Tactula 3.3 builds; install the matching released HACS version when available). Tactula's optional native integration brings the Advanced Timers module into Home Assistant as a real `timer_list` entity. Timers remain device-owned and continue to count without Home Assistant or the network.

## Requirements

- Home Assistant Core **2026.12.2 or later** (the first supported/test-target version; earlier versions are not supported).
- A configured Home Assistant MQTT integration, using the same trusted broker as Tactula.
- Tactula 3.3 firmware with the MQTT state SDK ([firmware source](https://github.com/MrSleeps/ESP32-Touchscreen-bedroom)).
- The matching Advanced Timers module ([user guide](https://github.com/MrSleeps/tactula-Modules/blob/main/modules/advanced-timers/USER_GUIDE.md)), running with **Allow MQTT timer control** enabled.
- For voice commands, a working Home Assistant Assist pipeline. Tactula Voice Assist must pass its registered device ID (already implemented in compatible Voice Assist builds).

No Companion app, extra broker connection, API token or manual YAML is required. Existing MQTT devices, entities, notifications and legacy command topics remain untouched.

## Install

Development: copy the complete `custom_components/tactula` directory from this branch into Home Assistant's `config/custom_components/` directory, then restart Home Assistant. For normal releases after merging/tagging, add this repository to HACS as a custom **Integration** repository and install Tactula. HACS packaging is present but not yet validated on an installed system.

In **Settings > Devices & services > Add integration**, select **Tactula** and submit. The integration uses the existing MQTT connection. It discovers every enabled, unambiguous firmware device already registered by MQTT (identifier `tactula_<six hex digits>`), including displays without Advanced Timers and offline displays. Each appears under Tactula as a linked logical integration device with a diagnostic **Connection** binary sensor driven by the firmware's retained online/offline status. The original MQTT device remains the physical device and retains all its entities, names and areas. Home Assistant 2026.8+ allows only one owning config entry per device, so the linked integration device is separate by design; the integration does not transfer ownership or duplicate the firmware controls.

### Upgrading from 0.1.0

Restart Home Assistant after updating. Existing **Advanced Timers** entities retain their unique IDs, entity IDs and settings, and remain attached to the actual MQTT device for native Assist routing. Only displays sending fresh, compatible module state expose a timer list. The old integration-owned device record, if present, is reused for the connection diagnostic and linked to its MQTT device without deleting it or changing user-assigned names or areas. Both physical and linked device IDs remain valid convenience-action targets; a Tactula without a running timer module does not silently route commands to another display. The new linked device copies the physical device's area on first creation only; subsequently both devices' user metadata is left alone. No firmware update or MQTT reconfiguration is needed.

The Tactula icon ships in the integration's `brand/` directory (Home Assistant 2026.3+); HACS catalogue display may use a separate cache.

Assign each Tactula MQTT device to its correct area, e.g. Bedroom, Office or Living room. Ensure its timer-list entity is enabled and exposed to Assist where relevant.

## Voice control with Jeeves

Using Home Assistant's native Assist conversation agent, speak from the intended Tactula's Voice Assist microphone:

- "Set a 15 minute pasta timer"
- "How long is left on my pasta timer?"
- "Pause the pasta timer"
- "Resume the pasta timer"
- "Add two minutes to the pasta timer"
- "Cancel the pasta timer"

These use the built-in Home Assistant timer intents; no custom sentences or replacement intent handlers are installed. Home Assistant selects the timer list attached to the originating device for a new timer. It also uses device and area context for finding existing timers; explicit room qualifiers for status/control depend on native Assist's language and matching behavior. For an external satellite, opt into its room timer-list alias in Configure and ensure its area has an unambiguous primary display. A bare start from an unpaired satellite or text Assist does not automatically route to a Tactula. Explicitly target the desired device in an action instead. Other conversation agents have their own timer support.

Native intent integration relies on Home Assistant's 2026.12.2 timer-list implementation and must be tested with the actual pipeline. Home Assistant's own delayed-command timers and other satellites are not replaced.

## Automations and actions

Home Assistant's native timer-list actions include create, list/get, pause, unpause, cancel, finish, add/subtract time and remove. Select the Tactula timer-list entity in Developer Tools > Actions. The following convenience actions target the existing Tactula device directly; choose it in the device picker.

```yaml
action: tactula.start_timer
data:
  device_id: YOUR_HA_DEVICE_REGISTRY_ID
  name: Pasta
  duration: 900
```

Duration is seconds (1–86399). The action also supports an optional response containing the new timer ID. `device_id` is the Home Assistant registry ID, not the six-digit MQTT suffix.

```yaml
action: tactula.pause_timer
data:
  device_id: YOUR_HA_DEVICE_REGISTRY_ID
  name: Pasta
```

Other named actions: `tactula.resume_timer`, `tactula.cancel_timer`, `tactula.restart_timer`, `tactula.add_minute`, `tactula.clear_timer`. Names are matched case-insensitively; ambiguous names are refused. Native timer-list actions can use the unique run ID when names collide.

Local timer slots are limited to six, including finished timers awaiting clearance. The MQTT protocol supports named or automatically named starts, and scoped controls support precise whole-second adjustments up to the module limit. Confirmed commands wait for the module acknowledgement; a rejected command or timeout is reported rather than optimistically claiming success. If a request times out, check the list/device before retrying.

## Architecture and failure behavior

- One integration entry reuses Home Assistant's MQTT client. It observes `tactula/+/status` and listens for module-specific non-retained state on `tactula/+/extensions/advanced-timers/state`.
- Discovery requires a current snapshot plus the canonical existing MQTT registry identifier `("mqtt", "tactula_<hex>")`. Lookup is scoped to the MQTT config entry; state received before status or registry creation is buffered only for the normal freshness window. Supported modules are identified by their versioned state contracts; other modules can gain platform adapters in later releases.
- The firmware owner loop collects bounded snapshots; the existing MQTT worker publishes them every two seconds without retaining timer names/state. A module-instance nonce plus run ID protects against outdated controls after reboot/reload. A random request token correlates acknowledgements. The integration serializes commands per device.
- Offline device state or missing heartbeats expires within approximately six seconds; Home Assistant marks the timer list unavailable. It never invents completion from a disconnect. The actual timer keeps running locally until the extension/device stops. A reboot or extension reload clears local timers, as before.
- Native timer-list timestamps and changes initiated on the touchscreen are sampled at heartbeat cadence; creation/finish timestamps for timers already present when HA connects are approximate (first observation). Canceled timers are archived in HA memory (up to six) until cleared or disconnected. The integration does not cause duplicate audio or change existing timer completion notifications.
- The broker remains the trust boundary. Keep it authenticated, use appropriate ACLs and do not expose it publicly. Timer names and state are visible to anyone permitted to subscribe. Voice and automation actions honor HA entity-control permissions. Disabling MQTT timer control prevents scoped commands while allowing read-only state.
- The optional Companion app remains responsible for pairing, galleries, sounds and page management; it is not required here.

## Testing

```sh
python -m unittest discover -s tests -v
python -m compileall -q custom_components tests
```

Protocol tests need only Python 3.12+. The HA-adapter tests require Home Assistant Core 2026.12.2, Python 3.14.2+ and its MQTT dependencies. CI is configured to run both. Firmware builds, installation, live MQTT packet timing, native Assist, HACS and hardware are not validated by unit tests.

For the initial firmware/module capability rollout, use an isolated candidate per board. For the 0.1.1 identity-only upgrade, compatible firmware/module builds can be reused. Use an existing non-production Tactula where possible:
1. Start a 15-second named timer from the device and check the HA list; pause, resume, add two minutes, restart/clear, and verify one completion alert.
2. Start a timer through `tactula.start_timer` and native `timer_list.create_timer`. Test a duplicate name, full six slots and an unnamed timer. No successful response for rejected/disabled commands.
3. Say the examples through Bedroom and Office Voice Assist; verify each start appears only on the originating device. Check status/pause/cancel and native time adjustments.
4. Stop the module, power-cycle a Tactula, disconnect Wi-Fi and broker, restart HA and reload the integration. Verify unavailable state, fresh discovery, no duplicate physical controls or replayed commands and local timers surviving HA downtime.
5. Test S3 and both P4 models, with the existing dashboard, MQTT controls and Companion pairing unchanged. Test one old firmware/module pair to confirm its existing behavior is preserved.
6. Upgrade an existing 0.1.0 install; verify the original MQTT device ID, name, area and timer entity ID survive; new installations create exactly one linked diagnostic device per MQTT display (no duplicated firmware entities). Verify legacy action targets still work, and check the icon in Settings > Devices & services.
7. Verify HACS installation after a release is published.

See [audit notes](docs/audit.md) for inspected code and native Assist compatibility.

## 0.2.0: room and global timers

Requires the matching Tactula 3.3 firmware and Advanced Timers module. Local timers remain authoritative on the device where they are created: HA coordinates visibility and remote actions, but never runs another countdown or plays completion audio. Assign each Tactula and external voice satellite to its HA area. The sole enabled Tactula is the room primary; when several are in the same area, mark exactly one **Primary display for Home Assistant room** in its module settings. No ambiguous fallback is made.

- In the Tactula web UI choose local, room or global default; use the scope switch in the custom timer editor for a per-timer override.
- Enable **Display shared room and global timers** on each receiving display.
- In HA integration Configure, select external voice satellite devices to opt into a native room timer-list alias. The alias resolves the room primary dynamically and delegates requests. A satellite with an existing non-Tactula timer list is not overridden. Test native Assist selection in the actual pipeline (including aliases and area disambiguation) before release.
- `tactula.start_timer` accepts `scope: local|room|global`. The existing device target can be an originating Tactula or an external satellite device in an area with an unambiguous primary. Native Assist starts use the owner's configured default; explicit global voice wording is not added to built-in HA sentences.
- Mirrored cards show up to six remote timers, with controls forwarded to the owner. MQTT payloads are non-retained and bounded, records use owner instance and run ID, and stale state expires. No HA/internet is needed for an already-running owned timer; shared projections require HA and MQTT.
- Receiver never plays completion audio. Owner's configured completion route and quiet settings remain in effect.

Acceptance checklist (Waveshare 7B/techo5 routing and native Sonos repeat playback exercised; other combinations pending): verify two displays in one area and a third in another, Dot and Tactula native Assist starts, primary ambiguity, legacy module/firmware, mirrored pause/add/restart/cancel, disconnect and reload, exactly one completion notification, and both S3/P4 builds. The options flow and native satellite aliases require HA Core 2026.12.2 runtime testing.

### Satellites that already have a native timer list

A satellite may already expose its own timer_list (for example techo5 Echo Dot). The opt-in room alias intentionally does not compete with an enabled native list. If you want the display to own the satellite's timers and be the only completion notifier, first clear any active timers on the satellite, then disable just that satellite's native timer-list entity in Home Assistant (not the satellite device or Assist entity). Select the satellite in Tactula integration options and confirm that its Room timers alias is available. This is reversible: remove the alias selection, reload the integration and re-enable the original native list. Verify the native Assist pipeline actually selects the alias before relying on it. Existing HA timer-list actions that target the original entity may need to be retargeted.
