# REGSTAT gatehouse display

REGSTAT shows the latest vehicle read from one camera on a dedicated kiosk page.
The status colour fills almost the whole screen, with a huge registration and a
compact Name and PSF area above it. The dark layout fits widescreen, square and
portrait displays without limiting the colour panel to a square.

![REGSTAT showing a synthetic Site Registered vehicle](images/regstat.jpg)

| Colour | Status |
| --- | --- |
| Green | Site Registered |
| Red | Site Unregistered, Blacklisted or Offboarded User |
| Blank black screen | Waiting for a fresh read |
| Dark panel with a message | Connection unavailable or sign-in needed |

The status is also written inside the colour panel. Shared registrations show **Shared
vehicle**, consistent with Plate log. Unknown vehicles show **Unknown** for Name.
An enabled Ignore entry suppresses a read; an enabled blacklist takes priority.

## Configure a camera

1. Open **Admin → Axis cameras** and edit the camera.
2. Enable **REGSTAT** and choose whether this screen requires sign-in.
3. Optionally enable flashing for red alerts and **Sound alerts**.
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

**Sound alerts** uses the same tones as the main PlateLog page: the success
chime for Site Registered, the sharper alert for Site Unregistered and Offboarded
User, and the whoop-whoop for Blacklisted. The categories enabled under **Admin →
Audible alerts** apply to REGSTAT too. Ordinary vehicle sounds require an imported
vehicle list; blacklist sound can work without one. Main-page browser mute
choices do not mute a separate kiosk.

Browsers may require an initial click on **Enable sound**. Sounds wait for the
same short recognition settling period as PlateLog and play once per passage;
an Update packet for the same passage does not repeat the tone. Hidden tabs do
not sound. Flashing respects the browser's reduced-motion preference.

## Freshness and unavailable cameras

Display expiry uses the PlateLog server's receipt time. Camera capture time
does not keep an old vehicle on the screen. When the configured display period
ends, REGSTAT clears the registration and person details and goes blank black.
An initial browser sound-permission button may remain visible. A connection
fault or sign-in requirement clears the vehicle and shows a visible message so
an unavailable screen is distinguishable from an idle camera.

Disabled cameras and disabled REGSTAT screens are unavailable. Removing a camera
removes its kiosk settings while retaining historical passages; adding that ID
again requires a new REGSTAT opt-in. REGSTAT reads only the current live database,
not quarterly archive files.
