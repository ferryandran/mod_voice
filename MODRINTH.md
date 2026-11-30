<!--
=== MODRINTH METADATA — isi di form project (bagian ini tidak ikut tampil) ===
Name:          VoiceDoor
Summary:       Doors that only open for their owner's voice — speaker verification (ECAPA-TDNN) through Simple Voice Chat, with one-time challenges, replay detection and Macaw's garage door support.
Project type:  Mod
Loaders:       Forge
Game versions: 1.20.1
Environment:   Client: Required · Server: Required
Categories:    Utility, Technology, Social
License:       MIT
Dependencies:  Simple Voice Chat (required), Macaw's Doors (required)
Source:        WAJIB cantumkan link repo — pemain butuh folder voice/ (server Python) dari sana
PERHATIAN:     mod ini tidak berguna tanpa server Python terpisah — tulis jelas di summary/deskripsi (sudah)
=============================================================================
-->

# 🎙️ VoiceDoor

**A door that only opens when its owner speaks.** Click the door, say something for four
seconds through Simple Voice Chat, and a speaker-verification model compares your voice with the
owner's voiceprint. Match → the door opens. No match → it stays locked.

> ⚠️ **Requires a separate voice server.** The mod records audio and sends it to a small Python
> API server (ECAPA-TDNN speaker verification) that you run yourself. Without it, doors never open.

---

## ✨ Features

- **Speaker verification**, not speech recognition — one owner is enough, no model training
  needed, and adding a new person never affects existing ones.
- **Voice Door block** plus protection for **Macaw's garage doors** (`/voicedoor claim`).
- **Several voices per door** — let your whole family in with `/voicedoor addvoice`.
- **Security built in** — API token, one-time challenges (45 s), replay detection, rate limiting,
  thresholds the client can only make stricter, and an optional spoken password / random
  numeric passphrase (off by default, `/voicedoor passphrase on|off`).
- **Decorative Kopdes logo panel** block (5×5 wall logo).
- English and Indonesian translations.

---

## 📦 Installation

### 1. Voice server (Python 3.10–3.13)

```bash
cd voice
python -m venv .venv
.venv\Scripts\activate          # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
python voice_api_server.py
```

The first start downloads the ECAPA-TDNN model (~80 MB) and prints an **API token** — copy it.

### 2. Minecraft (server and every client)

1. **Minecraft Forge 1.20.1** (47.3+)
2. `voicedoor-1.0.0.jar`
3. [Simple Voice Chat](https://modrinth.com/plugin/simple-voice-chat) 2.5.0+ for Forge 1.20.1
4. [Macaw's Doors](https://www.curseforge.com/minecraft/mc-mods/macaws-doors)

### 3. Connect them

In game, as an operator:

```
/voicedoor settoken <token from step 1>
/voicedoor status          → should say "Mode: verification"
```

---

## 🎮 How to use

1. Place a **Voice Door** (crafting: 2 gold ingots, 3 iron ingots, 1 redstone).
2. Look at it and run `/voicedoor register` — speak naturally for 4 seconds. Repeat 3–5 times
   for a stable voiceprint. The first person to register becomes the owner.
3. Click the door and speak when asked. It opens if your voice matches, and stays open until
   clicked again.

---

## ⌨️ Commands

| Command | Description |
|---|---|
| `/voicedoor register [name]` | Record a voice sample for the door you're looking at |
| `/voicedoor claim [member]` · `unclaim` | Protect / unprotect a door (including Macaw's garage doors) |
| `/voicedoor addvoice <a,b,c>` · `removevoice <member>` | Allow more voice profiles on a door |
| `/voicedoor allow <player>` · `deny <player>` | Share your door with another player |
| `/voicedoor info` · `status` · `help` | Door details / server status / full list |
| `/voicedoor settoken` · `setapi` · `setthreshold` · `setowner` · `clearowner` · `enroll` · `registerfile` · `password` · `setpassword` · `reload` | Operator tools |

Server settings live in `<world>/serverconfig/voicedoor-server.toml`.

---

## ❓ Good to know

- Made for fun and to stop realistic attacks on a Minecraft server (replaying recorded voice
  chat). It does **not** defend against voice cloning — don't use it to protect anything real.
- If the voice server runs on another machine, put it behind HTTPS or keep it on localhost.
- Simple Voice Chat reports its Forge version as `1.20.1-2.x.x`; the mod's dependency range uses
  the same format.

---

<details>
<summary>🇮🇩 Panduan singkat (Bahasa Indonesia)</summary>

**Cara install**

1. Jalankan server suara Python (folder `voice/`): `pip install -r requirements.txt`, lalu
   `python voice_api_server.py`, salin token yang dicetak.
2. Pasang di server **dan** client: Forge 1.20.1, `voicedoor-1.0.0.jar`, Simple Voice Chat,
   Macaw's Doors.
3. Di game (OP): `/voicedoor settoken <token>`, cek `/voicedoor status`.

**Cara pakai**

1. Pasang **Pintu Suara** (2 emas + 3 besi + 1 redstone).
2. Lihat pintunya, `/voicedoor register`, bicara 4 detik; ulangi 3–5 kali.
3. Klik pintu dan bicara saat diminta — terbuka kalau suaranya cocok.

</details>
