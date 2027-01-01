# Use your own iPhone

Choose the computer running Phone Harness. All three platforms use `ios`.

## Windows and Linux

You can control an iPhone on either platform with BetterMirroring. For
agent control, use the [Windows](../integrations/BetterMirroring/windows/README.md#connect-for-cli-use)
or [Linux](../integrations/BetterMirroring/linux/README.md#cli-access)
receiver. Both are experimental. Use the same trusted network and a
Bluetooth adapter that supports LE peripheral mode.

1. Give the agent permission to download and start the receiver. While
   connected, other programs running as your user can also control the phone.
2. Check `phone-harness iphone --help`. If missing, see [Older CLI](../install.md#older-cli).
   Run `phone-harness doctor ios`. Reuse a ready session. Otherwise check
   Bluetooth and OCR, then run `phone-harness iphone start`. Leave that terminal open.
3. Pair the unlocked phone with the computer and select the named receiver
   under **Control Center → Screen Mirroring**. Check that both connections
   use the same phone. Leave **Accessibility → Zoom** on at **1×** for touch.
4. Run `phone-harness doctor ios` again. Use `PHONE_HARNESS_PLATFORM=ios`
   for personal iPhone commands, especially if a cloud session is attached.
   Stop with Ctrl+C or Stop Mirroring. Each session lasts up to ten minutes.

For manual control, [download the preview](../integrations/BetterMirroring/README.md#downloads)
or run `phone-harness iphone preview` separately.

## Mac

Choose **iPhone Mirroring** or **BetterMirroring** before running diagnostics.
There is no default Mac iPhone connection. For one process set
`PHONE_HARNESS_IOS_BACKEND=apple` or `PHONE_HARNESS_IOS_BACKEND=bettermirroring`.
Use `PHONE_HARNESS_PLATFORM=ios` for each personal phone command.

To remember your choice, run `phone-harness config set ios.backend apple`
or `phone-harness config set ios.backend bettermirroring`. Clear a saved
choice with `phone-harness config unset ios.backend`.

### iPhone Mirroring

- A Mac on macOS 15 (Sequoia) or later, with the iPhone Mirroring app.
  Apple's own requirements apply: an iOS 18+ iPhone signed in to the same
  Apple ID, nearby, locked, with Bluetooth and Wi-Fi on.
- Python 3.10+ and the Mac-only dependencies, which the normal install pulls.
- Two macOS permissions for **the app that runs Python** (the terminal, or
  the agent's own app if it runs commands itself), in System Settings >
  Privacy & Security:
  - **Accessibility**: taps and typing. Takes effect at once.
  - **Screen Recording**: seeing the phone. Takes effect after that app
    restarts.
  macOS asks about the outermost app, not Python itself; `phone-harness
  doctor ios` prints its name when a permission is missing.

```bash
open "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
open "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
```

#### Steps only the user can do

1. Open iPhone Mirroring once and finish pairing (needs the phone in hand).
2. Grant the two permissions above, then restart the app that runs Python.

#### Check

`phone-harness doctor ios`. It checks each step in order and names the first
one that is missing. If it passes but taps or capture do nothing, look for a
macOS permission prompt on the Mac.

### BetterMirroring

Mac agent access needs a CLI with `ios.backend` in `phone-harness --help`
and an app with **Allow Agent**. The 0.3.4 release lacks these features.
For development, use the CLI and [Mac app](../integrations/BetterMirroring/mac/README.md#open-bettermirroring)
from the same checkout. Ask before installing or replacing either one.

1. On trusted Wi-Fi, [mirror the unlocked iPhone](../integrations/BetterMirroring/mac/README.md#set-up-your-iphone)
   to the receiver named in its tab. Keep it upright with **Accessibility → Zoom on at 1×**.
2. Select the saved phone in **Paired Devices**. For first-time pairing,
   use **Pair for Control** and **AssistiveTouch → Devices → Bluetooth Devices**.
   Confirm only matching codes. Verify the checked receiver on the physical
   phone before clicking **Enable Control**. A name alone cannot verify it.
3. Open **Connection details → Allow Agent** in that tab. For up to ten
   minutes, programs under your Mac account can read the mirrored screen
   and send input. Keep the tab selected. Use its 12-character **Agent**
   code for every command. Close the dialog before running the check.

```sh
PHONE_HARNESS_PLATFORM=ios PHONE_HARNESS_IOS_BACKEND=bettermirroring \
  PHONE_HARNESS_BETTERMIRRORING_SESSION=YOUR_AGENT_CODE phone-harness doctor ios
```

Use the same three variables for helper scripts. Leave `--session` and
`PHONE_HARNESS_SESSION` unset. Check the screenshot and recognized text
before any input. **Connection details → Stop Agent** revokes access.
Switching tabs, ending the stream or losing control also ends access.
Verify the phone again for a new grant. Keep the code out of saved settings.
