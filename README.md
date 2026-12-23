# JARVIS AI — Mobile Client Trial Edition (`CLIENTS_TRIAL_MOBILE`)

Standalone, zero-PC-required **Mobile PWA** version of JARVIS AI with **multi-user isolated accounts**, **2-day trial defaults**, **daily message limit**, **Ember Particle Orb**, **Live Talk**, **Image Studio**, **310+ Voices**, **Memory**, and **Notes** (`Studio` tab removed for client trials).

## Included Features
- **3 Login Options (Private per User):**
  - **Username + Password** (bina email ke — e.g. `client_01`)
  - **Gmail / Email + Password**
  - **Continue with Google** (optional — jab `GOOGLE_CLIENT_ID` set ho)
  - Har user ki chats, memory, notes, generated images, aur language/voice settings **bilkul alag & private** rahengi!
- **Ember Particle Orb** (touch-reactive 3D orb, tap to speak, **Live Talk** continuous mode)
- **ChatGPT-style Saved Chats** (`+ New Chat`, switch, delete)
- **Multi-API Failover Pool** (Groq, Gemini, OpenRouter, Cerebras, Mistral, Together)
- **310+ Edge-TTS Voices (21 Indian)** + Hindi / Hinglish / English switch
- **Detail-First AI Image Studio** (Sharp Typography PNG / HF FLUX.1 / OpenAI / Pollinations + Private Gallery)
- **Long-Term Memory** + **Quick Notes & To-Do List**
- **Trial Controls (pre-set in `.env.example`):** `TRIAL_DAYS=2`, `DAILY_MSG_LIMIT=50`, optional `ACCESS_PIN` (invite code for new signups).
- **Installable PWA:** Android/iPhone browser → **Add to Home screen**.

## 1. Local / Wi-Fi Test (Aapke PC Par)
1. `.env.example` ko `.env` copy karke apna `GROQ_API_KEY` dalein (optional `ACCESS_PIN` bhi set kar sakte hain).
2. **`START_MOBILE.bat`** par double-click karein.
3. Terminal mein dikh raha **Wi-Fi URL** mobile browser mein kholein → **Add to Home screen**.

## 2. Cloud Hosting (24x7 — Clients Sirf Link Kholein!)
Is `CLIENTS_TRIAL_MOBILE/` folder ko GitHub par upload karke **Render.com** (`render.yaml` ready!) ya **Railway** par deploy karein:
- Env Vars set karein:
  - `GROQ_API_KEY` (required) + optional backup keys (`GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `HF_TOKEN`)
  - `TRIAL_DAYS=2`
  - `DAILY_MSG_LIMIT=50`
  - `ACCESS_PIN=123456` (optional — taaki sirf wahi clients signup kar sakein jinko aap PIN dein)
  - `GOOGLE_CLIENT_ID=...` (optional — real Google button ke liye)
- Client ko sirf apna **`https://your-app.onrender.com`** link (aur optional PIN) bhej dein!

## Google Sign-In (`GOOGLE_CLIENT_ID`) Setup (Optional, Free)
1. https://console.cloud.google.com/ → naya project banayein.
2. **APIs & Services → OAuth consent screen** → External select karke save karein.
3. **Credentials → Create Credentials → OAuth client ID → Web application**.
4. **Authorized JavaScript origins** mein apna local ya Render URL add karein.
5. Client ID ko `.env` / Render Env Vars mein `GOOGLE_CLIENT_ID=` ke aage paste karein.

## Honest Mobile Limits
Phone browsers Windows PC files, mouse/keyboard, Chrome profiles, USB ADB, ya Wi-Fi CSI control nahi kar sakte. Baaki saare mobile AI, voice, image, memory, aur notes features standalone chalte hain.
