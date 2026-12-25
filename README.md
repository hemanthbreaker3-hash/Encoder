<div align="center">

  # ⚡ ALONEKINGSTAR — Video Encoder Bot

  <p>
    <b>A high-performance Telegram bot for compressing, encoding, watermarking, and remuxing video files.</b><br>
    <i>Powered by <b>cbgram + cbcrypto</b>, Python, MongoDB, and FFmpeg.</i>
  </p>

  <p>
    <a href="https://t.me/ALONEKINGSTARBACKAGAIN"><img src="https://img.shields.io/badge/Channel-ALONEKINGSTAR-blue?style=for-the-badge&logo=telegram"></a>
    <a href="https://t.me/ALONEKINGSTARBACKAGAIN"><img src="https://img.shields.io/badge/Contact-@ALONEKINGSTARBACKAGAIN-blueviolet?style=for-the-badge&logo=telegram"></a>
    <a href="https://t.me/ALONEKINGSTARBACKAGAIN"><img src="https://img.shields.io/badge/Engine-cbgram%20%2B%20cbcrypto-green?style=for-the-badge&logo=python"></a>
  </p>
</div>

---

## 🚀 One-Command VPS Deployment (`deploy.vps`)

Only the **5 main credentials** are required (`API_ID`, `API_HASH`, `BOT_TOKEN`, `OWNER_ID`, `MONGO_URI`). `LOG_CHANNEL` is completely optional and can be configured anytime in `/panel`:

```bash
export API_ID="123456"
export API_HASH="your_api_hash"
export BOT_TOKEN="123456:ABC..."
export OWNER_ID="123456789"
export MONGO_URI="mongodb+srv://..."
# Optional:
# export LOG_CHANNEL="-100..."
# export SUDO_USERS="111 222"
# export PORT="8080"
# export ACCESS="auto"      # auto | sudo | nonroot
# export SKIP_BUILD="0"     # set 1 to skip docker build
bash deploy.vps
```

### What `deploy.vps` Handles Automatically
* **Access Modes:** `ACCESS=auto | sudo | nonroot` (never calls `sudo` in `nonroot` mode).
* **Strict `.env` Priority:** `config.py`/defaults `<` existing `.env` `<` shell `export VAR=...`.
* **Multi-Instance Isolation:** Auto-assigns a unique `COMPOSE_PROJECT_NAME` per directory and auto-picks the next free `PORT` if the configured port is busy.
* **Fast Cached Redeploys:** Rebuilds with Docker build cache by default (`SKIP_BUILD=1` skips build, `REBUILD_NO_CACHE=1` forces a clean rebuild).

---

## 🎛 Admin Control Panel (`/panel`)

Send `/panel` in Telegram to manage everything live without editing files:
* **📢 Channels & Log:** Add/remove dump channels (by ID, `@username`, or forwarded message), set/clear optional Log Channel, toggle Auto-Post.
* **👥 Auth & Sudo:** Add/remove authorized chats & sudo users, toggle Public Mode.
* **🏷 Branding & Watermark:** Edit Metadata tag & Watermark text live (updates static & motion ASS watermarks instantly).
* **🛠 Bot Controls:** Clean temp files, purge waiting queue, download logs, or restart the bot.

---

## 🤖 Commands List

| Command | Description |
| :--- | :--- |
| `/start` | Welcome screen & quick buttons. |
| `/help` | Full commands guide. |
| `/panel` | **[Admin]** Interactive Control Panel (Channels, Log, Auth, Branding, Ops). |
| `/settings` | Open interactive encoding settings panel. |
| `/vset` | View summary of your active settings. |
| `/reset` | Reset your settings to defaults. |
| `/dl` | Encode a replied/attached Telegram video. |
| `/af` | Interactive audio track reordering & encode. |
| `/ddl [url] \| [name]` | Download & encode from Direct Link or Google Drive. |
| `/batch [url/reply]` | Batch encode an archive or Drive folder. |
| `/thumb` | View, set, or delete custom upload thumbnail. |
| `/queue` | Browse active & queued encoding tasks. |
| `/status` | Live CPU/RAM/Disk & active task dashboard. |
| `/stats` | Detailed server & bot statistics. |
| `/speedtest` | **[Sudo]** Run server network speedtest. |
| `/clean` / `/clear` | **[Sudo]** Clean temp files / purge waiting queue. |
| `/logs` | **[Sudo]** Download bot log file. |
| `/restart` / `/update` | **[Sudo]** Restart or update from `UPSTREAM_REPO`. |

---

## 📢 Official Channel & Support

* **Brand:** **ALONEKINGSTAR**
* **Telegram Handle:** [@ALONEKINGSTARBACKAGAIN](https://t.me/ALONEKINGSTARBACKAGAIN)
* **Official URL:** https://t.me/ALONEKINGSTARBACKAGAIN
