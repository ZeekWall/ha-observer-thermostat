# Observer TSTAT0201CW local API protocol

Reverse-engineered from captured traffic of an Observer Communicating Thermostat
(model `TSTAT0201CW`, firmware `CESR131611-5.02`, sold under the Arcoaire/ICP/Carrier
family) with a 2-stage furnace and variable-speed AC, single zone. This is what the
integration implements; **"Confirmed"** means seen on the wire, **"Unverified"** means
inferred or not yet observed. Serial numbers, PINs and dealer details are intentionally
omitted.

## Transport

* Plain HTTP, no authentication, to the server address configured on the thermostat
  (`Host: <ha-ip>:<port>`). The thermostat is the only client; it initiates everything.
* Requests are `POST` with `Content-Type: application/x-www-form-urlencoded` and a
  single field: `data=<url-encoded XML>`. Root elements carry `version="1.7"`.
* Responses are XML (we answer `version="1.9"`) or empty `200`.
* The thermostat polls roughly every **4 s** (`status`, then `odu_status`), with silent
  gaps of up to ~95 s. After the server has been unreachable it backs off for minutes;
  re-saving the server address / reconnecting Wi-Fi on the thermostat makes it retry.

## How a command reaches the thermostat

1. HA records a *desired* value.
2. The next `POST /status` is answered with `<configHasChanges>on</configHasChanges>`.
3. The thermostat `GET`s `/systems/<serial>/config` and applies it.
4. It POSTs `/notifications` ("System settings updated") listing what it changed.
5. Subsequent `/status` reports show the new values. **Zone setpoints and hold** are
   confirmed from `/status`; **mode and the HA-only config values** (backlight, humidity,
   lockout) are confirmed by the notification, because `/status` does not carry them.

Changes made on the thermostat itself are reported through the same channels, plus a
config echo (below). A command not delivered within 3 minutes is dropped.

## Endpoints (thermostat → server)

| Request | Content | Status |
|---|---|---|
| `GET /Alive?sn=<serial>` | Reply `alive` (text/plain). | Confirmed |
| `GET /time/` | Reply `<time><utc>…Z</utc></time>`. | Confirmed |
| `POST /systems/<serial>/status` | Main state, every ~4 s. Reply carries the ping rates and `configHasChanges`. | Confirmed |
| `GET /systems/<serial>/config` | The config to apply; only requested after `configHasChanges=on`. | Confirmed |
| `POST /systems/<serial>` | **Config echo**: the thermostat's full config (`<system><config>…`). Sent on connect and after *local* (wall-unit) changes; not after pushed changes. | Confirmed |
| `POST /systems/<serial>/notifications` | Acknowledgement with `<change id="…">` entries. | Confirmed |
| `POST …/odu_status`, `…/idu_status` | Outdoor/indoor unit telemetry. | Confirmed |
| `POST …/equipment_events` | Fault/event history list. | Confirmed |
| `POST …/profile`, `…/dealer`, `…/dealer_config`, `…/idu_config`, `…/odu_config` | Identity and installer configuration, sent on connect. Read-only here. | Confirmed |
| `POST …/history` | Lifetime counters (see below). Observed alongside daily fault uploads. | Confirmed |
| `POST …/idu_faults`, `…/odu_faults` | Fault lists observed alongside daily history uploads. On the observed unit the entries are inconsistent (codes do not match descriptions; repeated blocks), so they are captured but not interpreted. | Confirmed, unreliable |
| `GET …/weather`, utility events | Never requested, even though the `/status` reply advertised a weather ping rate: no such request in 23 h of capture, nor at connect time. Not implemented. | Not requested |

Default ping rates we advertise in the `/status` reply: weather 14400 s, history 86400 s,
IDU faults 86400 s, ODU faults 86400 s, IDU status 300 s, equipment events 60 s.

### Investigating gaps after daily reports

In one installation, ten consecutive groups of history and fault uploads were each
followed by about 31 minutes without recorded requests. The next request was
`/Alive`. Both `history` and `odu_faults` appeared last on different days.
The cause is unknown.

Under **Configure**, each report interval can be set independently in whole hours
from 12 to 48. All default to 24. The server advertises these values in seconds
in each status reply. Firmware may ignore changes or defer them until reconnect.

The trial below uses the communication diagnostics from [PR #2](https://github.com/ZeekWall/ha-observer-thermostat/pull/2).
Install that change first. Each options change reloads the integration, clears
pending commands and resets diagnostic counters.

1. Save baseline diagnostics with all three intervals at 24 hours. Wait for pending
   commands to clear. Change only history to 48 hours.
2. Check a fresh status reply for `historyPingRate` of 172800 and both fault
   rates of 86400. Use `communication.last_reports` and the capture timestamps
   to verify when the thermostat actually uploads each report.
3. Check whether a gap follows the first pair of fault reports without history.
   If it does, a history upload is unnecessary for that gap. If all three reports
   still arrive together, the trial cannot isolate history. A reconnect may also
   reset the timer before the 48-hour report arrives.
4. Save diagnostics before restoring all intervals to 24 hours. End the trial
   early if outages increase.

### Connection workaround

With history set to 48 hours and both fault reports at 24, one installation
still sent all three uploads about 24½ hours apart. Both groups were followed
by 31 minutes of silence. The interval change did not isolate history.

**Close connection after daily reports** tests whether a persistent HTTP
connection is involved. When all three distinct reports arrive within five
minutes, the server sends the usual empty HTTP 200 for the last report with
`Connection: close` and closes that socket after the response. The listener
stays up. The thermostat still initiates the next request. If the firmware
deliberately stops polling, closing the socket may have no effect.

1. Save baseline diagnostics and wait for pending commands to clear. Enable
   only the connection option. Keep the existing reporting intervals.
2. After the next group, inspect `communication.last_report_group` in fresh
   diagnostics. Check `close_requested` and `last_endpoint`. The field
   `next_status_seconds` measures time from the last report to the first valid
   status, including polls omitted by capture deduplication. It stays null
   until that poll arrives. A null group means no complete group since setup.
3. Compare several cycles with the baseline and confirm all three reports still
   arrive. If delays persist or reports disappear, save diagnostics and turn
   the option off. Changes reload the integration and reset the counters.

## `/status` fields

Flattened `<status>` (zone 1 fields live under `<zones><zone id="1">`):

| Field | Meaning |
|---|---|
| `rt` | Room temperature °F (zone) |
| `rh` | Room humidity % |
| `oat` | Outdoor air temperature °F |
| `mode` | **Resolved** operating mode (`off`, `cool`, `heat`). With the setting `auto` it reports the currently active one, so the *setting* must be read from the config echo. |
| `fan` | Fan setting: `auto`, `low` (continuous; the wall unit calls this change `continuous_fan`). `med`/`high`: unverified. |
| `hold` | `on`/`off` (zone) |
| `htsp`, `clsp` | Heat / cool setpoint °F (zone). While no hold is active these are the schedule's current values. |
| `coolicon`, `heaticon`, `fanicon` | Equipment running (`on`/`off`) |
| `filtrlvl` | Filter level; `0` when the thermostat shows "Service filter". Believed to be percent remaining (unverified). |
| `servicelvl` | Service reminder level (`0` observed) |
| `period` | Current schedule period index (1–4) |
| `day` | Day id, Sunday = 1 |
| `lat`, `damper` | Not populated on this system |

## `odu_status` / `idu_status`

* `odu_status`: `odutype` (e.g. `proteusac`), `opstat` (`off`, `stage 2`, …), `iducfm`,
  `oducoiltmp`, `oat`, `blwrpm`, `mincoolstage`, `maxcoolstage`, `minheatstage`,
  `maxheatstage`. `opstat` appears twice, the second time blank; keep the first value.
* `idu_status`: `idutype` (e.g. `furnace2stg`), `iducfm`, `blwrpm`, `inducerrpm`,
  `lockoutactive`, `lockouttime`.

## `history`

Lifetime counters, observed alongside fault reports approximately 24 hours after the first status following connection: `<history><odu>` with `powercycles`, `defrostcycles`,
`coolcycles`, `heatcycles`, `onhours`, `defrosthours`, `coolhours`, `heathours`, and `<idu>`
with `powercycles`, `blowercycles`, `heatcycles`, `onhours`, `blowerhours`, `heathours`.
Observed ODU values are plausible for a ~10-year-old air conditioner (about 22,000 cooling
hours over ~72,000 cycles, about 90,000 powered-on hours); the IDU values were not
(0 hours, 2.7 million heat cycles), so only the ODU counters are exposed as sensors.
Resolution is whole hours.

## `equipment_events`

`<events><event id="N">` with `source` (`idu`/`odu`), `equip`, `code`, `description`,
`localtime` (`  7/18/26 12:07AM`, thermostat-local), `occurrences`, `active`. Event 1 is
the most recent. The integration shows the first event only while `active=on`.

## Config (`/config` response and config echo)

```xml
<config version="1.9">
  <atom:link rel="self" …/> …           <!-- links, ignored by the thermostat -->
  <timestamp>…Z</timestamp>
  <mode>cool</mode>                       <!-- setting: off | cool | heat | auto -->
  <fan>auto</fan>
  <zones>
    <zone id="1">
      <name>Zone 1</name>
      <hold>on</hold>
      <htsp>62</htsp><clsp>68</clsp>      <!-- only present while hold=on -->
      <otmr>22:15</otmr>                  <!-- hold end, HH:MM; empty = indefinite -->
      <program>…</program>                <!-- see Schedule -->
    </zone>
    <zone id="2"/> … <zone id="6"/>       <!-- empty stubs -->
  </zones>
  <timeFormat>12</timeFormat><dst>on</dst><volume>high</volume><soundType>click</soundType>
  <scrLockout>off</scrLockout><scrLockoutCode>…</scrLockoutCode>
  <humSetpoint>45</humSetpoint><dehumSetpoint>45</dehumSetpoint>
  <blight>30</blight>                     <!-- percent -->
</config>
```

The integration builds `/config` by taking the thermostat's own last echo and changing
only the fields HA changed, so the schedule, names and untouched settings are preserved.

### Holds (confirmed)

* A setpoint change **is** a hold: `hold=on` plus `htsp`/`clsp` and `otmr`.
* From the wall unit, changing the temperature offers a hold *until a time*; the time seen
  was 15 minutes before the next schedule period (e.g. 22:15 with a 22:30 period).
  Pressing Hold first and then changing the temperature gives an **indefinite** hold
  (`<otmr/>` empty). This is the origin of the integration's "Hold Duration" (0 = until
  the next period) and "Indefinite Hold" options.
* An empty or already-past `otmr` in a pushed config makes the thermostat drop the hold
  within seconds, taking the setpoint with it. This was the cause of changes "not
  sticking" in earlier versions. Indefinite holds pushed from HA (empty `otmr`) are
  **unverified**.
* While `hold=off` the zone has no `htsp`/`clsp`/`otmr`; setpoints come from the schedule.

### Notification change ids (confirmed)

`op_mode` (mode), `continuous_fan` (fan), `zone_hold` (hold and its setpoints),
`zone_schedule` (schedule edited on the wall unit). A mode change is confirmed only by
`op_mode`. Ids for backlight, humidity and lockout changes were never observed, so any id
not listed here confirms those.

## Schedule (read-only in this integration)

`<program><day id="1">…</day>` for days 1–7 (Sunday = 1), each with periods
`<period id="1"><time>06:30</time><htsp>60</htsp><clsp>64</clsp></period>` — four periods
per day on the observed unit. An empty `<program/>` in a pushed config did **not**
erase the schedule. Writing a program has not been tried.

## Installer configuration (read-only, never written)

`dealer_config` (sent on connect only; limits and system options such as `cfgdead`, `cfgchgover`,
`lascoollckout`, `maxhtsp`, `minclsp`, `filterinterval`, `zonesused`), `idu_config`,
`odu_config`, `dealer`, `profile` (`brand`, `model`, `firmware`, stage counts,
capacities, zone sensors). Treated as diagnostics only.

## Capturing traffic

The integration records requests and responses with the serial redacted (diagnostics
download, plus `/config/observer_thermostat/captures/capture.jsonl`). Polling endpoints
(`status`, `odu_status`, `idu_status`, `equipment_events`, `Alive`, `time`) are logged
only when their content changes or every 10 minutes (with a `repeats` counter); all
other requests are always logged.
