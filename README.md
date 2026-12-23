# YT Video Generator

Topic likho → video banti hai → aap dekhte ho → Upload dabate ho.

## Chalana

```powershell
.\.venv\Scripts\python.exe run.py
```

Browser mein http://127.0.0.1:5050 khulega. Naye PC par pehle `py -3.11 -m venv .venv`, phir `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` aur `npm install` chalao.

## Music aur animations

Animations aur music Settings → Video mein band/chalu hote hain. Apne royalty-free gaane use karne hain to unhe
`music/devotional`, `music/mystery`, `music/energetic`, `music/calm` ya `music/sad` folder mein daalo.

## Picture motion

Settings → Video → "Picture motion" chalu karein to still pictures mein gehraai wala motion aata hai (free, isi PC par).
Pehli baar lagbhag 27 MB ka depth model apne aap download hota hai.
Harkat video render ke waqt graphics card par banti hai. Graphics card na ho to processor banata hai, tab kaafi time lagta hai.
Voice aur depth model: agar onnxruntime ka GPU package laga ho, to app card aur processor dono ko ek baar naapkar tez wala chunti hai.
Ye setting nayi videos ke liye hai. Kisi bani hui video par "Add motion" / "Remove motion" button se badlein;
har video par "Motion added" ya "No motion" likha dikhta hai.

## Long video ke saath short

Creation tab mein "Also make a short video for this topic" chalu karein. Main video ke baad ek alag 9:16 short banti hai:
uski apni script, main video ki hi pictures, aur aakhir mein "poori video channel par hai" wali line.
Option band rakh kar banayi gayi short bilkul aam short hoti hai. Main video 16:9 ho to short mein pictures ke kinare kat jaate hain.

## Keys (Settings mein daalo)

Har service mein kai keys jod sakte ho. Key galat ho, quota khatam ho ya block ho to agli apne aap chalti hai.
YouTube mein ek hi client chalta hai, kyunki login usi se juda hota hai.

| Key | Kyon | Kharcha | Kahan se |
|---|---|---|---|
| GROQ_API_KEY ya GEMINI_API_KEY | script, ideas | free tier | console.groq.com / aistudio.google.com |
| CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN | AI artwork (characters ke saath) | roz free quota | dash.cloudflare.com → Workers AI |
| PEXELS_API_KEY | asli stock video clips | free | pexels.com/api |
| FAL_API_KEY | AI artwork, "best" mode | ~$0.003 per image | fal.ai |
| YOUTUBE_CLIENT_ID + SECRET | upload, trends, views | free | Google Cloud Console |

`ai-workflow-yt` app mein jo keys pehle se save hain, wo apne aap use ho jati hain.

Image key ek bhi na ho to sirf free scenery (bina insaan) banti hai.

## ₹500 limit

Har paid image se pehle kharcha jodा jata hai; limit paar hone wali ho to paid call hoti hi nahi.
Ye sirf is app ka fal.ai ka hisaab hai. ElevenLabs ya Gemini ka paid plan lo to unki limit unke dashboard mein lagao.
fal.ai par prepaid balance rakhna sabse pakki rok hai.

## YouTube connect

1. Google Cloud Console → naya project → "YouTube Data API v3" enable.
2. OAuth consent screen banao, apne aap ko test user add karo.
3. Credentials → OAuth client (Web application). Redirect URI: `http://127.0.0.1:5050/oauth/callback`
4. Client ID/Secret Settings mein daalo → **Connect YouTube**.

Google ke mutabik unverified API project se upload hui video **private** reh sakti hai. Public karne ke liye
YouTube API audit form bharna pad sakta hai. Tab tak: Download karke YouTube Studio se khud upload karo.

## Script instructions

Topic ke neeche "Script instructions" box hai. Khaali chhodo to AI poori script khud likhta hai. Kuch likho (points, order,
kahani, ending, ya apni poori script; Hindi, English ya Hinglish) to script usi ke hisab se banti hai.
Koi baat chhoot gayi lage to video ke card par "Your instruction may be missing" dikhta hai.

## Upload ka sahi time

Har video banne par uske card par (aur terminal mein) "Best time to upload" dikhta hai: YouTube, Instagram aur Facebook
ka agla accha time, India time (IST) mein. App sirf time dikhata hai, khud kuch post ya schedule nahi karta.

Time badalne ke liye `upload_times.json` Notepad mein kholo, time badlo, save karo. App band karne ki zaroorat nahi.
Sources aur unke matbhed bhi usi file mein likhe hain. Bina video banaye dekhna ho:

```powershell
.\.venv\Scripts\python.exe -m factory.upload_times
```

## Views ke liye

- Views ki guarantee koi tool nahi de sakta.
- "Topic ideas do" trending videos aur aapke purane views dekh kar ideas deta hai (YouTube connected ho to).
- Upload se pehle dekho: pehli 2 second mein rukne ki wajah hai? Facts sahi hain?
- Roz 1 achhi video, 10 ek jaisi se behtar hai. YouTube template wale mass-produced videos ko monetize nahi karta.
- Test mode (OAuth "Testing") mein Google login lagbhag 7 din mein expire ho sakta hai; dobara Connect dabao.

## Auto news on GitHub (free, PC band ho tab bhi)

GitHub Actions roz 5 news videos banata aur upload karta hai: **5:00, 6:00, 17:00, 18:00 aur 18:35 (India time)**.
Har run time se ~55 minute pehle shuru hota hai, us waqt ki top news mein se nayi story chunta hai (pichhle 4 din wali
dobara nahi), video banata hai, aur theek time par YouTube, Facebook aur Instagram par daalta hai. Render Hugging Face
Space par hota hai; Space na chale to GitHub ki machine khud render karti hai.

Email: har error par turant mail (error log ke saath), aur har 2 din mein status report. Gmail key chahiye.

**Ek baar ka setup (apne PC par):**

1. App kholo → Settings → API keys → **Gmail**: apna Gmail address aur uska *App password*
   (Google Account → Security → 2-Step Verification on → App passwords). **Test** dabao, mail aana chahiye.
2. YouTube Google Cloud project ka OAuth consent screen **"In production"** karo. "Testing" mein sign-in 7 din mein
   khatam ho jaata hai, phir upload ruk jaayega.
3. GitHub CLI se login (`gh auth login`), phir:

   ```powershell
   python tools/github_secrets.py aapka-email@gmail.com
   ```

   Ye aapki settings, keys aur YouTube sign-in ko repo ke encrypted **Secrets** mein daalta hai.
   Koi key badlo ya YouTube/Facebook/Instagram dobara connect karo to ye command dobara chalao.
4. `.github/workflows/auto-news.yml` **main** branch par hona chahiye: GitHub scheduled runs sirf main se chalata hai.
5. Test: GitHub → Actions → **Auto news videos** → Run workflow → mode **test**. Video banegi par upload nahi hogi;
   run ke neeche "test-video" se download karke dekho.

Topic badalna ho (jaise sirf cricket news): repo Settings → Secrets and variables → Actions → **Variables** →
`AUTO_NEWS_TOPIC`. Time badalne ho to workflow file mein cron aur `case` dono line badlo (cron UTC mein: IST − 5:30).
Har run ka hisaab `autopilot-data` branch mein `runs/` ke andar rehta hai.

Dhyan: PC wali app mein "Auto news videos" **Off** rakho, warna dono jagah se video upload hogi.
