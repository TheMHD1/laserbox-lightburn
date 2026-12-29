# Laserbox model compatibility

The supported hardware is the **original Makeblock Laserbox Education**, a 40 W CO₂ machine with model prefix **MLP** and variant **`V_low_ST407`**. It completed jobs using the stock controller and LightBurn Pro 2.2.00. See [hardware results](TESTED.md).

## Identify a machine

The Windows launcher checks identity during **Pair Laserbox**. From a source installation, use `laserbox find`. This reads the version and prints the variant, connection and support status. The model prefix is the first three letters of the serial number. Keep the full number private.

| Model and variant | Driver status | Basis |
|---|---|---|
| MLP / `V_low_ST407` | **Tested** | Original Education configuration used for workshop tests. |
| MLD, MLN or MLR / `V_low_ST407` | Untested | Related electronics with a different machine identifier. |
| Original 40.15 family / `V_low_GD407` | Untested | Different motion controller and board firmware. |
| Original 40.15 family / `V_high` | Untested | Different purifier configuration. |
| `V1` | Refused | The name alone cannot identify the motion board. |
| MLM | Refused | Different controller family and job format. |
| Other identifiers | Refused | No matching profile. |

The Windows desktop pairing flow accepts the tested configuration. For an unrecognized device, preserve the model check. Directions, travel limits and focus behavior can differ. Rotary operation and newer xTool hardware are outside the supported configuration.

## Related variants

A source build offers frame-only mode for eligible untested family members through `--try-untested-model`. The driver enforces the restriction again before transfer. A qualified technician should first compare the bed dimensions, axis directions, safety circuits, focus system and controller versions. Use the [offline simulator](INSTALL.md#simulator-from-source) for software checks.

Keep an unverified machine in frame-only mode. A successful frame establishes neither power control nor interlock behavior. Commissioning requires independent verification of output isolation, shutdown and the machine’s protective systems.

## Share a compatibility report

Use the [model report form](https://github.com/TheMHD1/laserbox-lightburn/issues/new/choose). Include the model prefix, variant, versions, connection and observations. Review any diagnostics before sharing. Omit full serial numbers, personal paths, network details, camera URLs, photos and credentials.

For developers, [machine profiles](../laserbox/profiles.py) define support status and [the converter](../laserbox/live_job.py) handles job layout, direction, focus, power and air. Add tests for new variants, start with untested status and document independent hardware results before promoting a profile. See [controller notes](knowledge/README.md) and [contributing](../CONTRIBUTING.md).
