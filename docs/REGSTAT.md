# REGSTAT gatehouse display

REGSTAT shows the latest vehicle read from one camera on a dedicated kiosk page.
The registration fills a large square, with Name and PSF above it.

![REGSTAT showing a synthetic Site Registered vehicle](images/regstat.jpg)

| Colour | Status |
| --- | --- |
| Green | Site Registered |
| Red | Site Unregistered, Blacklisted or Offboarded User |
| Neutral | Waiting for a fresh read, connection unavailable or sign-in needed |

The status is also written inside the square. Shared registrations show **Shared
vehicle**, consistent with Plate log. Unknown vehicles show **Unknown** for Name.
An enabled Ignore entry suppresses a read; an enabled blacklist takes priority.

## Configure a camera

1. Open **Admin → Axis cameras** and edit the camera.
2. Enable **REGSTAT** and choose whether this screen requires sign-in.
3. Optionally enable flashing and sound for red alerts.
4. Choose how long to show each read; the default is **30 seconds**.
5. Save, then open the camera's **REGSTAT** link.

The address is `/REGSTAT/<camera-id>`, for example `/REGSTAT/main-gate`.
Each camera has its own settings and URL. The commissioning Tester can also have
a screen while Tester intake is enabled.

## Kiosk access

Use the browser's approved kiosk or full-screen configuration and open the camera
URL. REGSTAT does not show the normal navigation or Admin controls. It updates
automatically, so operators do not need to refresh the page.

REGSTAT is disabled until an administrator enables it for that camera. Its
sign-in choice is independent of the main Plate log sign-in setting. With
REGSTAT sign-in off, anyone who can reach the URL can see that camera's latest
registration, Name and PSF. Use the site's normal network access controls.
Requiring sign-in uses an existing enabled user account or administrator session.

Browsers may require an initial click on **Enable sound**. Sound is played once
per red-status passage; an Update packet for the same passage does not repeat
the tone. Flashing respects the browser's reduced-motion preference.

## Freshness and unavailable cameras

Display expiry uses the PlateLog server's receipt time. Camera capture time
does not keep an old vehicle on the screen. When the configured display period
ends, REGSTAT clears the registration and person details and returns to neutral.
A lost connection also clears the status rather than retaining an old green
panel.

Disabled cameras and disabled REGSTAT screens are unavailable. Removing a camera
removes its kiosk settings while retaining historical passages; adding that ID
again requires a new REGSTAT opt-in. REGSTAT reads only the current live database,
not quarterly archive files.
