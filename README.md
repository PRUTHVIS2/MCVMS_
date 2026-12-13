# MCVMS: multi-camera video management with zone rules and plate reading

MCVMS watches several cameras at once. You draw zones on a camera picture and say what should raise an alert there, for
example "a truck or bus in this zone between 09:00 and 17:00". When it happens you get an alert, a short video and, for
cars and trucks, the number plate as far as it could be read.

Everything runs on one Windows PC with an NVIDIA graphics card. No video, picture or plate leaves the PC.

| If you want to | Read |
|---|---|
| Install and start the system | this file |
| Set up cameras, zones and rules | [docs/USER_GUIDE.md](docs/USER_GUIDE.md) |
| Show the system to somebody | [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) |
| See how well it works, with numbers | [docs/RESULTS.md](docs/RESULTS.md) |
| Know why something was built this way | [docs/DECISIONS.md](docs/DECISIONS.md) |

## Before you use it on real people

Videos of people and number plates are personal data (India: DPDP Act 2023). The department has to settle these points
first.

- [ ] Written approval to record people and vehicles at these places
- [ ] Signs that tell people about the cameras
- [ ] Who may have an account, and who decides about it
- [ ] How long videos are kept is approved (`config/storage_policy.yaml`)
- [ ] Who answers when a person asks about their data or wants it deleted
- [ ] Consent of everyone filmed for test data

The system records no sound and recognises no faces. Watching, keeping and deleting a video is written to an audit log.

## 1. Install

Commands are for PowerShell, starting in the folder that contains this file.

### Programs

| Program | Version used | Needed for |
|---|---|---|
| Windows 10 or 11 with a current NVIDIA driver | Windows 11, RTX 4070 Ti | everything; without a graphics card analysis is slow |
| [Python](https://www.python.org/downloads/) | 3.11 | backend |
| [Node.js](https://nodejs.org/) | 24 | web page |
| [FFmpeg](https://www.gyan.dev/ffmpeg/builds/) with `ffmpeg` and `ffprobe` on the PATH | 9.0 | recording and clips |
| [MediaMTX](https://github.com/bluenviron/mediamtx/releases) | 1.21.1 | live pictures in the browser |
| [Git](https://git-scm.com/) | any | downloading |

MediaMTX needs one change: open `mediamtx.yml` next to the program and set `api: true`. MCVMS uses this to tell MediaMTX
which cameras exist.

### Backend

```powershell
cd backend
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install torch==2.6.0 torchvision==0.21.0 --index-url https://download.pytorch.org/whl/cu124
.venv\Scripts\python -m pip install -e ".[dev]"
cd ..
```

PyTorch is installed first and from its own address. Otherwise pip installs a version that cannot use the graphics card.

### Web page

```powershell
cd frontend
npm ci
cd ..
```

### Passwords

```powershell
Copy-Item .env.example .env
```

Open `.env` and set:

- `OWNER_USERNAME` and `OWNER_PASSWORD`: the first login. They are used only when there is no owner yet.
- `JWT_SECRET`: a private random text. This command prints one:
  `backend\.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(48))"`

`FERNET_KEY` has no effect at the moment. Camera addresses are encrypted with the key in `config/app.yaml`, which anyone
with this repository knows, so treat the database file as if the camera passwords were written in it.

### Plate reading (optional)

Without these files everything else works and the System page says that plate reading is off. The downloads take about
1 GB in total.

Plate detector (AGPL-3.0):

```powershell
New-Item -ItemType Directory -Force data\models | Out-Null
curl.exe -L -o data\models\plate.pt https://huggingface.co/morsetechlab/yolov11-license-plate-detection/resolve/main/license-plate-finetune-v1s.pt
```

Plate reader (Awiros ANPR-OCR, Apache-2.0). It runs in its own Python environment because PaddlePaddle and PyTorch do not
go well together:

```powershell
py -3.11 -m venv data\envs\paddle
data\envs\paddle\Scripts\python -m pip install paddlepaddle==3.3.1 safetensors==0.8.0 opencv-python-headless numpy PyYAML scikit-image pyclipper shapely requests tqdm
git -c core.longpaths=true -c core.autocrlf=false clone https://huggingface.co/Awiros/anpr-ocr data\models\awiros_anpr_ocr
cd data\models\awiros_anpr_ocr
Rename-Item images samples
git -c core.longpaths=true clone --filter=blob:none --sparse https://github.com/PaddlePaddle/PaddleOCR.git
git -C PaddleOCR sparse-checkout set ppocr
git -C PaddleOCR checkout 5cf92330404ea5860077b488557bdce2268e980e
cd ..\..\..
```

Check that it works (the last line must say `passed`, not `skipped`):

```powershell
cd backend
.venv\Scripts\python -m pytest -q tests/test_plates.py -k awiros_matches
cd ..
```

The vehicle and person detector (`yolo11n.pt`, AGPL-3.0) is downloaded by itself at the first start.

## 2. Run

Use three terminals.

```powershell
# 1: live pictures
C:\path\to\mediamtx\mediamtx.exe

# 2: backend
cd backend
.venv\Scripts\python -m uvicorn app.main:app --port 8000

# 3: web page
cd frontend
npm run dev
```

Open <http://localhost:5173> and log in with the owner from `.env`. Next step: [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

Stop a program with Ctrl+C. The backend then closes its recordings, which can take a few seconds.

- **Always start the backend from the `backend` folder.** It stores its data in `data` below the folder it was started
  from, so from another folder it starts with an empty database.
- **Use the page on the server PC.** The live pictures are addressed to `localhost`, so on other PCs the Live Wall stays
  black. `--port 8000` without `--host` also keeps other PCs out.

### Demo without cameras

This shows every page with drawn videos and invented plates, in a folder of its own:

```powershell
cd backend
.venv\Scripts\python -m app.tools.seed_demo
cd ..\data\demo
..\..\backend\.venv\Scripts\python -m uvicorn --app-dir ..\..\backend app.main:app --port 8000
```

Start the web page as above. To begin again, stop the backend and delete the folder `data\demo`.

### A video file as a camera

```powershell
cd backend
.venv\Scripts\python -m app.tools.fake_camera C:\path\to\video.mp4 --cam cam01
```

Then add a camera with the address `rtsp://localhost:8554/cam01`.

## 3. Test

```powershell
cd backend
.venv\Scripts\python -m pytest -q

cd ..\frontend
npx tsc -b
npm test
npx playwright install chromium     # once
npm run test:e2e
```

Start the backend once before the first test run. One test checks that the tests leave your own database untouched, so there
has to be one. The other backend tests need neither camera nor graphics card nor model files. Tests that need one of them are skipped with a
reason. Playwright uses its own answers instead of a backend, and needs port 5173.

## 4. Settings

| File | Content |
|---|---|
| `config/app.yaml` | device, plate engine, clips, time limits |
| `config/storage_policy.yaml` | how long videos are kept, what happens when the disk is full |
| `.env` | first login and signing key; never commit it |

A misspelled key in the storage or plate settings stops the start and names the key. After a change, restart the backend.

## 5. Where the data is

| Folder | Content |
|---|---|
| `backend/data/mcvms.db` | users, cameras, rules, events |
| `backend/data/clips` | event videos, key pictures and plate pictures |
| `backend/data/recordings` | raw recording of the last hours |
| `data/models`, `data/envs` | downloaded models and the plate reader's Python |

None of this is in git. To back up, stop the backend and copy `backend/data`.

Videos are deleted automatically after 14 days (low), 30 days (medium) or 90 days (critical), but never while the event is
still open or the video is marked "Keep video". [docs/USER_GUIDE.md](docs/USER_GUIDE.md) explains the rules.

## 6. Troubleshooting

| What you see | What to do |
|---|---|
| "Cannot reach the server" on the page | The backend is not running, or not on port 8000. Look at its terminal |
| Empty system after a restart | The backend was started from the wrong folder. Start it from `backend` |
| Everybody must log in again after each restart | `JWT_SECRET` is missing, shorter than 32 characters or the public example |
| Login says too many attempts | Wait a minute, then try again |
| Camera stays offline | Try its address in VLC first. Then use *Test Stream* in Setup. The address must start with `rtsp://` |
| Live Wall is black but events arrive | MediaMTX is not running, `api: true` is missing, or you are not on the server PC |
| "No CUDA device" on the System page | PyTorch was installed without graphics card support. Repeat the PyTorch line of the install |
| "Plate reading is off" | `data/models/plate.pt` is missing. The backend log names the file |
| Plates are always unreadable | The plate must be at least 60 pixels wide in the picture. See "Placing a camera" in the user guide |
| Event says the video is being prepared | Normal for about a minute after the event. After many events at once it takes longer, because the videos are cut one after the other |
| Event has no video | The event page gives the reason. Low-severity rules make no video by default |
| "The database is damaged" at the start | Follow the message: move the file away, then run `python -m app.tools.rebuild_index` from `backend` |
| The disk is full | Above 90 % old videos are deleted early, above 95 % recording stops. Acknowledge old events so that their videos may go |

## 7. Limits you should know

- Plates are read for cars and trucks only. Two-wheeler plates are usually not readable with the cameras used here.
- "Heavy vehicle" means the detector said truck or bus. It was not yet measured with real lorries and buses.
- Nothing was measured at night or in rain.
- Colour of vehicles is not recognised, so rules on colour never fire.
- Anyone on the network who can reach MediaMTX can watch the live streams; they have no login.
- The trigger mark in a video can be up to about 2 seconds late; the seconds before the event are always included.

The measurements are in [docs/RESULTS.md](docs/RESULTS.md).

## 8. Licences of the parts

Ultralytics YOLO and the plate detector are AGPL-3.0: whoever passes this system on, or offers it over a network, must
also offer its source code under AGPL-3.0. Awiros ANPR-OCR and PaddleOCR are Apache-2.0. Name the models and their
licences in a publication.
