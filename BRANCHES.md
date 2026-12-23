# Branches aur versions

Ye file 18 December 2026 tak ka hisaab hai. Nayi branch ya bada badlav aaye to yahan ek line jodein.

## Kaunsi use karein

**`main`** — sabse naya aur sabse zyada features wala version. Roz ke kaam ke liye yahi.
(Ek dhyan: isme poori video render karke test hona abhi baaki hai.)

## Branches

| Branch | Kis commit par | Kya hai | Kab use karein |
|---|---|---|---|
| `main` | `90fac20` + ye file | Stable line: version 1 se 7 tak sab kuch | Hamesha, jab tak koi dikkat na ho |
| `feat/render-deploy` | `fb1851b` + autopilot | GitHub Actions par roz 5 auto news videos, error/status email | Auto upload ke liye (main mein merge karna hoga) |
| `feat/news-mode` | `0636a06` + news mode | News mode: web se latest news dhoondh kar uske facts aur photos se video | News wali videos ke liye |
| `feat/version-6` | `main` ke barabar | Agle badlav ke liye nayi branch | Naya kaam yahan |
| `feat/version-5` | `90fac20` + ye file | Version 7 isi par bana; ab `main` ke barabar | Purana record |
| `feat/version-4` | `e1a9a8f` | Version 6 isi par bana | Purana record |
| `feat/next-changes` | `7f5db55` | Version 4 aur 5 isi par bane; ab `main` ke barabar | Purana record |
| `feat/animations-music` | `6b41359` | Version 3 tak: animations, music, effects. ElevenLabs tone aur Hindi helpers nahi | Naye version mein kuch bigde to wapas yahan |

## Versions (purane se naye)

| # | Commit | Kya aaya | Kaisa tha |
|---|---|---|---|
| 1 | `ac916c0` | Topic → script → voice → pictures → video → review → upload | Buniyad. Kaam poora, par video saada: na animations, na music |
| 2 | `501aedd` | 5 animated screens, mood music, sound effects, transitions | Pehli baar video "edited" laga |
| 3 | `6b41359` | 4 aur animations (kul 9), naye effects, behtar hook, key Test button, tez render | Dikhne mein bada sudhaar |
| 4 | `4546487` | ElevenLabs v3 mein expression wali narration | Sirf ElevenLabs walon ke liye fayda; Supertonic/Piper waise hi |
| 5 | `7f5db55` | Voice speed aur preview, Hindi translate/Roman, har voice ke liye alag script, adhe sentence ka fix, niche ke hisab se topics | Supertonic + Hindi ke liye bada sudhaar |
| 6 | `e1a9a8f` | Instagram aur Facebook upload, voice testing, auto speed, behtar script | Teeno jagah upload |
| 7 | `90fac20` | Upload ka sahi time, script instructions, kahani wali script, interest check, VS card ka fix | Abhi ka sabse naya; poori video render karke test hona baaki |

## Kaam ke commands

Saari branches dekhna:

```powershell
git branch -a
```

Kisi branch par jaana (pehle app band karein, baad mein dobara chalayein):

```powershell
git switch feat/animations-music
```

Wapas sabse naye par:

```powershell
git switch main
```

Purani branch par `.venv` folder "untracked" dikh sakta hai; use commit na karein. Version 1-4 bhi isi `.venv` se chalte hain.
