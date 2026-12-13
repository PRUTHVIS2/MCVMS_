# Demo script, 10 minutes

Shows: a heavy-vehicle rule from zone to alert (milestone A), people rules and plate search. Times are the minute in which
each part starts.

## Before the audience arrives (15 minutes)

1. **Use consented footage only.** The live part needs a clip with a pickup or truck passing close to the camera. On the
   development PC, `01M6MGM47KX5S0848803Z1QQXX.mp4` below `backend\data\clips` works. It shows real people, so do not show
   it outside the project. Any other clip must be tried first.
2. Create the demo data. It is drawn, says SYNTHETIC in every video and has its own folder. If `data\demo` is already
   there, delete that folder first.

   ```powershell
   cd backend
   .venv\Scripts\python -m app.tools.seed_demo
   ```

3. Start four terminals, each in the project folder:

   ```powershell
   # 1
   C:\path\to\mediamtx\mediamtx.exe
   # 2
   cd data\demo
   ..\..\backend\.venv\Scripts\python -m uvicorn --app-dir ..\..\backend app.main:app --port 8000
   # 3
   cd frontend
   npm run dev
   # 4
   cd backend
   .venv\Scripts\python -m app.tools.fake_camera <path to the clip> --cam demo-live
   ```

   If port 8000 is in use, the normal backend is still running. Stop it first.
4. Log in at <http://localhost:5173> with the owner from `.env`.
5. **Setup & Rules > Cameras > Add Camera**: name `demo-live`, address `rtsp://localhost:8554/demo-live`. Wait until it is
   online. Open the Live Wall once; the first picture takes a few seconds.
6. Go through the parts below once. Then delete the zone you made, so that you can draw it again.

## The demo

### 0:00 What it is

**Show:** Live Wall, camera `demo-live`.

**Say:** "The system finds vehicles and people on every camera. It runs on this PC; no video leaves it. The other two cameras
are drawn demo data."

### 1:00 A normal zone cannot raise alerts

**Do:** Setup Wizard, camera `demo-live`, **Continue to Draw Zones**. Set the zone kind to **Normal**.

**Say:** "A normal zone is only a named area. Rules are refused here, in the page, the server and the database. Only a
special zone can raise alerts."

### 2:00 A rule for heavy vehicles

**Do:**

1. Switch to **Special**, name it "Entrance", and draw the whole yard, up to the road at the back but without it.
2. **Save Special Zone & Build Rule**. "Heavy vehicle in zone" is already chosen.
3. **Tick "Always armed".** The preset works only from 09:00 to 17:00, Monday to Saturday.
4. Read the summary aloud, continue, and click **Save and Arm Rule**.

**Say:** "I describe what I want in one sentence, and the system repeats it in plain words."

### 4:00 The alert

**Do:** Live Wall. Wait for the truck, at most 35 seconds. Then open **Alerts**.

**Say:** "Type, plate, rule, camera and time are in the alert."

**Do:** Open the newest entry under **Events & Clips**. The video needs up to a minute; go on with the next part meanwhile.

### 5:30 People

**Do:** **Setup & Rules > Zones & Rules**, camera "DEMO Yard". Show the rule "Person in the yard". Then filter the events
by person and open one.

**Say:** "The same rules work for people: entering, staying too long, too many at once, crossing a line. Faces are not
recognised."

### 6:30 Finding a plate

**Do:** In **Events & Clips**, type `dm10` into the plate field. Two events of the same car appear. Open one and show the
plate picture next to the text.

**Say:** "A part of the plate is enough. The text can be wrong, so the picture is always next to it. Only vehicles that
triggered a rule can be found."

**Do:** Clear the field and show the entry marked as not readable.

### 8:00 The truck's video

**Do:** Open the truck event again. Click **Jump to Trigger**, then go back some seconds.

**Say:** "The video starts 15 seconds before the trigger. The system waits until it is sure that this is a truck, so the
truck may already be further away at the trigger."

### 9:00 Honest numbers

**Do:** **System Health**: disk, cameras, plate reading.

**Say:** "With three cameras it analyses 12 pictures per second each; the goal was 8. It reads 76 % of car and truck
plates exactly in daylight; the goal was 80 %. Two-wheelers do not work. Night and real lorries are not measured yet."

## If something fails

| Problem | Do this |
|---|---|
| Live picture stays black | Go on with Alerts and Events; they do not need it. Check MediaMTX later |
| No alert after a minute | Is "Always armed" ticked? Does the zone reach to the back of the yard? Otherwise show "Heavy vehicle in the yard" from the demo data |
| A second alert does not come | Normal: the rule pauses for 5 minutes after an alert. Events are still added |
| The truck's video is not ready | Show a demo event; its video is always there |
| Camera cannot be added | Skip to 5:30; everything from there works with the demo data |
| The page says it cannot reach the server | Restart terminal 2, then log in again |
| Nothing works | Show the pictures you took during the rehearsal, and the chart in [RESULTS.md](RESULTS.md) |

## Afterwards

Stop the four terminals with Ctrl+C and delete `data\demo`.
