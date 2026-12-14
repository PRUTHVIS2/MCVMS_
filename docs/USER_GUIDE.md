# User guide

For the person who sets up MCVMS (owner or admin) and for those who watch it (In-charge). Installing and starting the
system is in the [README](../README.md).

## Words used here

| Word | Meaning |
|---|---|
| Zone | An area or a line drawn on a camera picture |
| Normal zone | A named area without rules |
| Special zone | A zone that may have rules |
| Rule | What to look for in a special zone, when, and how serious it is |
| Event | Something a rule noticed, with video and details |
| Alert | The message about an event that somebody should look at |

## Who may do what

| | Owner | Admin | In-charge |
|---|---|---|---|
| Create users and choose what they see | yes | no | no |
| Cameras, zones, rules, calendar | yes | yes | no |
| Live Wall, events, videos | yes | yes | only the cameras and pages they were given |
| Acknowledge events and alerts | yes | yes | same |
| Dismiss alerts, mark false alarms, "Keep video" | yes | yes | no |
| System page, audit log | yes | yes | only if the owner allows it |

## First set-up

### 1. Add a camera

1. Open **Setup & Rules**, tab **Cameras**, and click **Add Camera**.
2. Enter a name and the RTSP address, for example `rtsp://user:password@192.168.1.100:554/live`.
3. Leave **Enable Vehicles Detection & License Plate OCR** on. Leave **Enable ID Card Check** off; that function does not
   exist.
4. Save, then click **Test Stream**. "Live OK" means the picture arrives.

The address is never shown again. To change it, click **Edit** and type a new one.

#### Placing a camera

Plates depend on the camera more than on the software.

- Plates are only tried when they are at least 60 pixels wide. 120 to 150 pixels are much better.
- Look along the road, at most 20 to 30 degrees from the side.
- Use a short exposure. A blurred plate stays unreadable.
- Choose a place where vehicles drive slowly, such as a gate.

### 2. Draw a zone and add a rule with the wizard

Open **Setup & Rules**, tab **Setup Wizard**.

1. **Features.** Choose the camera and leave vehicle detection on.
2. **Draw Zone.**
   - Choose **Polygon** for an area or **Line**. A first shape appears; drag its points to the right place. Or clear it and
     click your own points: at least three for an area, two for a line. For a line, the red arrow shows the direction that
     counts, and **Flip** changes it.
   - What counts is the point where the vehicle or person touches the ground. Draw the zone on the ground.
   - Choose **Special** if you want a rule here, then **Save Special Zone & Build Rule**. A **Normal** zone cannot have
     rules.
3. **Rule Builder.** Pick something under **Start from** and adjust the sentence. Read the **Summary**: it says in plain
   words what will happen. Then click **Save and Arm Rule**, or **Save as Paused** to switch it on later.

What you can start from:

| Vehicles | People |
|---|---|
| Heavy vehicle in zone (truck, bus) | Person in zone |
| Vehicle stays too long | Person stays too long |
| Vehicle count above threshold | Person count above threshold |
| Vehicle crosses line | Person crosses line |

For *any* vehicle in an area, choose "Heavy vehicle in zone" and switch off **Heavy vehicles only**.

**Make zones for heavy vehicles large.** The system watches a vehicle for a moment before it says "truck" or "bus", and the
rule then waits its 2 seconds. A vehicle that leaves the zone within about 4 seconds can be missed.

Useful settings:

- **For at least N seconds:** how long it must last. This keeps short detection errors out.
- **Schedule:** days and hours in which the rule works. 22:00 to 06:00 goes over midnight.
- **Active from / until:** for rules that are only needed for some weeks.
- **Cooldown:** pause before the same rule reports again.
- **Escalation:** for example 5 events in 10 minutes become critical.
- **Alert expiry:** after this time an alert nobody touched is closed by itself.
- **Pre-roll / Hold:** seconds of video before and after.

| Severity | Video by default | Use it for |
|---|---|---|
| Low | none | keeping a record |
| Medium | 10 s before and after | things to look at today |
| Critical | 15 s before, 20 s after | things to look at now |

### 3. Keep a broad rule running where you want plate search

**Plates are stored only with events.** A car that triggers no rule cannot be found later by its plate.

On each camera where you want plate search, draw a line across the road and add "Vehicle crosses line" with severity
**Low**. Each car or truck that crosses then leaves an entry with its plate, and nobody is disturbed by a loud alert.

### 4. Add holidays

In **Calendar Exemptions** you can switch rules off for certain dates, for all rules or for one camera.

### 5. Create users

Open **Users & Audit** and click **Add New User**. For an In-charge, tick the cameras and the pages this person needs.
Without a camera they see no live video, events or alerts. **Edit access** changes this later and works at once, also when
the user is signed in.

## Every day

The sun or moon button in the top bar switches between light and dark mode. The browser remembers it.

### Live Wall

Shows all cameras with boxes around what was recognised. Click a camera to enlarge it. Dashed amber zones have rules, dotted
grey ones do not. The bell at the top shows new alerts.

The Live Wall shows pictures only on the server PC.

### Alerts

- **Acknowledge** when you have looked at it.
- **Dismiss** (owner and admin) when it was no problem. You must give a reason.
- A rule that fires again while its alert is open adds to that alert. It then says how many times and since when.

### Events & Clips

Filter by camera, severity, status, kind and time, or type part of a plate. Click an event to see:

- the video, with **Jump to Trigger**. The video is ready about a minute after the event. The trigger mark can be up to
  2 seconds late, so start a little earlier;
- three key pictures;
- for cars and trucks, the plate picture and the text that was read;
- **Acknowledge**; owner and admin also see **Mark False Alarm** and **Keep video**.

How to read a plate:

| Shown | Meaning |
|---|---|
| `KA01AB1234` | Several pictures agreed. It can still be wrong, so compare it with the plate picture |
| `KA01AB12` with "Plate not readable" | Something was read, but a part is probably missing |
| Plate unreadable | Nothing reliable was read |

Never decide about a person or a vehicle from the text alone. [RESULTS.md](RESULTS.md) says how often it is wrong.

### Audit log

**Users & Audit > Audit Log Feed** shows who did what: sign-ins, opened videos, acknowledged events, false alarms with their
reason, and changes to cameras, zones, rules and users. Automatic deletions are hidden at first; to see them, change the
**What people did** filter.

## How long videos are kept

| Video of | Kept for |
|---|---|
| Low event | 14 days |
| Medium event | 30 days |
| Critical event | 90 days |
| Raw recording | 12 hours |

Entries without video stay for a year.

A video is **not** deleted while one of these is true:

- The event is still open. **Acknowledge events when they are done, otherwise the disk fills up.**
- Somebody clicked **Keep video**.
- It is from before the day in `keep_recorded_before` in `config/storage_policy.yaml`. This protects the labelled test
  videos.

When the disk gets full:

| Disk used | What happens |
|---|---|
| 80 % | A warning |
| 90 % | The oldest raw recording and videos are deleted early. Videos younger than a day stay |
| 95 % | Recording stops and new events have no video. Alerts still work |

To change the numbers, edit `config/storage_policy.yaml` and restart the backend. To stop all automatic deletion, write
`enabled: false` under `retention:`.

A check reads all videos again once a week. If a file was changed or damaged, its event says so.

## System page

Look here when something seems wrong: state and speed of each camera, disk, graphics card, plate reading, the start-up
checks, and how many plates could be read.

| You see | Meaning |
|---|---|
| Analysis speed far below 8 pictures per second | Too many cameras for this PC |
| Plate pictures dropped | More vehicles than the plate reader can handle; some plates are missing |
| Low plate read rate | Dirty lens, darkness, or the camera was moved |

## What the system does not do

- It does not recognise faces or ID cards, records no sound and does not follow a vehicle from one camera to another.
- It does not recognise vehicle colour.
- It does not send e-mails or SMS. Somebody has to look at the page.
- It is not proof. A person has to look at the video before anything is decided.
