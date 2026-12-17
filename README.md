# Save Restricted Content Bot — ready package

Private channel (forwarding/saving off) se video + PDF utha ke apne channel me **original quality** me daalta hai.
Compression nahi, resume hai (ruk gaya to wahi se aage), flood-wait safe hai.

---

## 1. Setup (ek hi baar)

### Termux (phone)
```bash
termux-setup-storage          # Allow dabao
cd ~/storage/downloads/savebot-pro
bash install.sh
```

### VPS / Linux
```bash
cd savebot-pro
bash install.sh
```

### Free bot panel (bot-hosting.net jaise)
1. Signup → **New project / Deployment** → runtime **Python**
2. Saari files upload karo (ya zip upload karke extract)
3. Console me: `pip install -r requirements.txt`
4. Start command: `python3 bot.py`

---

## 2. Chalao

```bash
bash run.sh
```
Screen pe ye dikhe:
```
BOT ONLINE @tumhara_bot
Ready. Telegram me /start bhejo.
```

Termux/VPS pe band na ho iske liye:
```bash
tmux new -s bot
bash run.sh
# Ctrl+B chhodo, phir D dabao  -> detach
```
Wapas dekhna ho: `tmux attach -t bot`

---

## 3. Telegram me setup (4 step)

| Step | Command | Kya karna hai |
|---|---|---|
| 1 | `/login` | phone bhejo `+91xxxxxxxxxx` → OTP tumhare Telegram app me aayega → wahi paste karo (2FA ho to password) |
| 2 | `/setsrc https://t.me/+AbCdEf...` | source private channel ka invite link |
| 3 | `/setdest @tumhara_channel` | apna destination channel |
| 4 | `/go` | copy shuru 🚀 |

**Do zaroori cheezein ( warna "no access" aayega ):**
- Jis account se `/login` kiya wo **source channel ka member** ho
- Wahi account **destination channel me admin** ho → permission: **Post messages**

Bas, itna ho gaya to `/go` chala do.

---

## 4. Commands

```
/login              account login (OTP yahan hi)
/logout             session hatao
/setsrc <link>      source channel (private invite link chalega)
/setdest <link>     destination channel (@name ya invite link)
/go                 copy shuru
/status             progress + speed + ETA
/cancel             rok do
/stats              kitna save hua
/reset              history saaf (agli /go sab dobara copy karega)
/workers 1-4        speed (default 2, flood aaye to 1)
/api <id> <hash>    apna API use karna ho to
/help               saare commands
```

---

## 5. Files kya kya hai

| File | Kaam |
|---|---|
| `bot.py` | poora bot (ek file) |
| `config.json` | token + settings (token already daal diya hai) |
| `requirements.txt` | libraries |
| `install.sh` | ek baar setup |
| `run.sh` | start (+ crash pe auto restart) |
| `user.session` | login ke baad khud banta hai — **isko kisi ko na do** |
| `data.db` | resume history — delete mat karo (warna dobara sab copy hoga) |
| `tmp/` | download temp, khud saaf ho jata hai |

---

## 6. Speed kitni

Ek account se safe: **~60–120 files/hour** (chhoti PDF fast, 1GB+ video slow).
`/workers 2` default. Flood wait aaye to `/workers 1`.
1000 files ≈ 8–15 ghante (normal, Telegram ki limit hai).

## 7. Kya nahi hoga

- Jis channel me **"Restrict saving content"** on hai — wahan se koi bhi bot file nahi nikal sakta (Telegram ka server-side block hai, code ka lafda nahi). Forwarding off ho to chalega.
- 2GB se badi single file non-premium account se upload nahi hoti (skip ho jayegi). Premium ho to `config.json` me `max_file_mb` badha do.

## 8. Problem aaye to

| Error | Matlab | Fix |
|---|---|---|
| `Cannot find any entity` | account source channel ka member nahi | us account se channel join karo, phir `/setsrc` dobara |
| `You're not an admin` / `ChatWriteForbidden` | destination me admin nahi | admin banao + **Post messages** permission |
| `FloodWaitError` | bahut tez | `/workers 1` karo, bot khud wait karta hai |
| `BOT ONLINE` nahi aaya | token galat ya network | token check `config.json` |
| `ModuleNotFoundError: telethon` | library nahi lagi | `bash install.sh` |
