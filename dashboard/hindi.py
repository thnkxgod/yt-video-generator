"""Easy Hindi for the dashboard: the pages are drawn in English and, when the Hindi button is on, every fixed text
(tabs, buttons, headings, notes) is swapped for plain, everyday Hindi. Video titles, stories and names stay as they are.
Only text between tags and placeholders change; scripts, styles, form names and links are never touched."""
import html as _html
import re

HI = {
    # menu and header
    "News videos": "न्यूज़ वीडियो", "Auto news videos": "ऑटो वीडियो", "Today": "आज", "Create": "बनाओ", "Videos": "वीडियो",
    "Waiting": "तैयार रखी", "Posts": "फोटो पोस्ट", "Music": "म्यूज़िक", "Settings": "सेटिंग", "Problems": "दिक्कतें",
    "Technical": "टेक्निकल", "Log out": "लॉग आउट", "Install app": "ऐप लगाओ", "Theme": "रंग", "Loading…": "लोड हो रहा है…",
    "GitHub Actions": "GitHub Actions",
    # login
    "Admin dashboard. Enter the dashboard password to continue.": "डैशबोर्ड खोलने के लिए पासवर्ड डालें।",
    "Password": "पासवर्ड", "Show": "दिखाओ", "Keep me logged in for 14 days": "14 दिन तक लॉग इन रखो", "Log in": "लॉग इन",
    "Wrong password.": "पासवर्ड गलत है।",
    "Too many wrong passwords. Wait 10 minutes and try again.": "कई बार गलत पासवर्ड। 10 मिनट बाद फिर कोशिश करें।",
    # today
    "Last 7 days": "पिछले 7 दिन", "Today's videos": "आज की वीडियो", "change times": "टाइम बदलो", "Making now": "अभी बन रही है",
    "Starting": "शुरू हो रही है", "Before the first run": "पहली बार से पहले", "Missed": "छूट गई", "no run took this time": "इस टाइम पर कोई वीडियो नहीं बनी",
    "Online": "ऑनलाइन", "Skipped": "छोड़ी गई", "Skip": "छोड़ो", "Unskip": "वापस चालू करो", "Failed": "फेल", "Scheduled": "टाइम तय",
    "Being made": "बन रही है", "Planned": "तय है", "Uploading": "अपलोड हो रही है", "Making": "बन रही है",
    # videos
    "My videos": "मेरी वीडियो", "Your videos": "आपकी वीडियो", "Newest first.": "सबसे नई सबसे ऊपर।", "Time": "टाइम",
    "Video": "वीडियो", "Status": "हालत", "Watch": "देखो", "When": "कब", "Your topic": "आपका टॉपिक", "No videos yet.": "अभी कोई वीडियो नहीं।",
    "Planned today": "आज के तय टाइम", "Today's news videos on your channel: planned, being made, online, and any problem (India time).":
        "आपके चैनल की आज की वीडियो: कौन-सी तय है, कौन-सी बन रही है, कौन-सी ऑनलाइन है, और कोई दिक्कत (भारत का टाइम)।",
    "All your channel's videos of the last 14 days (India time).": "आपके चैनल की पिछले 14 दिन की सारी वीडियो (भारत का टाइम)।",
    "No planned times. Add them under Settings.": "कोई टाइम तय नहीं है। सेटिंग में जोड़ें।",
    "(topic not picked yet)": "(टॉपिक अभी चुना नहीं)",
    # create
    "Make your own video": "अपनी वीडियो बनाओ", "Type a topic. The video is made for you in about 25 minutes.":
        "टॉपिक लिखो। करीब 25 मिनट में वीडियो बन जाएगी।", "Want a photo post instead?": "फोटो पोस्ट चाहिए?",
    "Create a post": "पोस्ट बनाओ", "What is it about?": "वीडियो किस बारे में है?", "Mode": "तरीका",
    "Facts & stories mode": "फैक्ट और कहानी", "News mode": "न्यूज़",
    "Interesting facts or a story about it, told like a story with AI pictures. Goes to the main channel.":
        "इस पर मज़ेदार फैक्ट या कहानी, AI फोटो के साथ। मेन चैनल पर जाएगी।",
    "Interesting facts or a story about it, told like a story with AI pictures. Goes to your channel.":
        "इस पर मज़ेदार फैक्ट या कहानी, AI फोटो के साथ। आपके चैनल पर जाएगी।",
    "The latest news on it: facts from news sites, real photos only, breaking-news style and sound. Goes to the Global channel.":
        "इस पर ताज़ा खबर: न्यूज़ साइट से सच्ची बातें, असली फोटो, ब्रेकिंग न्यूज़ जैसा अंदाज़। BGMI न्यूज़ चैनल पर जाएगी।",
    "The latest news on it: facts from news sites, real photos only, breaking-news style and sound. Goes to your channel.":
        "इस पर ताज़ा खबर: न्यूज़ साइट से सच्ची बातें, असली फोटो, ब्रेकिंग न्यूज़ जैसा अंदाज़। आपके चैनल पर जाएगी।",
    "Language": "भाषा", "Hindi": "हिंदी", "English": "अंग्रेज़ी", "The video is spoken and written in Hindi.": "वीडियो हिंदी में बोली और लिखी जाएगी।",
    "Everything in English: script, voice, captions, title and thumbnail.": "सब कुछ अंग्रेज़ी में: बोलना, लिखा हुआ, टाइटल और थंबनेल।",
    "Shape": "आकार", "Portrait (9:16)": "खड़ी (9:16)", "Landscape (16:9)": "लेटी (16:9)",
    "Standing video: YouTube Short, Instagram and Facebook Reel.": "खड़ी वीडियो: YouTube Short, Instagram और Facebook Reel।",
    "Wide video: a normal YouTube video (Instagram shows it with bars).": "चौड़ी वीडियो: आम YouTube वीडियो।",
    "How long?": "कितनी लंबी?", "Where?": "कहाँ जाएगी?", "YouTube, Facebook and Instagram": "YouTube, Facebook और Instagram",
    "Your YouTube channel": "आपका YouTube चैनल", ", public": ", सबके लिए", "Only YouTube, private": "सिर्फ YouTube, प्राइवेट",
    "To watch it yourself first in YouTube Studio.": "पहले खुद YouTube Studio में देखने के लिए।",
    "Anything to add? (optional)": "कुछ और जोड़ना है? (चाहें तो)", "When should it go online?": "कब ऑनलाइन जाए?",
    "Instead of a planned video": "किसी तय वीडियो की जगह", "Your video takes that time; the planned one is not made.":
        "आपकी वीडियो उस टाइम पर जाएगी, तय वाली नहीं बनेगी।", "As soon as it is ready": "जैसे ही बन जाए",
    "(about 25 minutes)": "(करीब 25 मिनट)", "At a time I choose": "मेरे चुने टाइम पर", "Let me watch it first": "पहले मैं देखूँगा",
    "It waits in the Waiting tab until you post it.": "ये 'तैयार रखी' टैब में रुकेगी, जब तक आप पोस्ट न करें।",
    "Tip: YouTube takes about 6 videos a day, and the planned videos use most of them. Times are India time.":
        "ध्यान दें: YouTube दिन में करीब 6 वीडियो लेता है, ज़्यादातर तय वीडियो में लग जाती हैं। टाइम भारत का है।",
    "Make video": "वीडियो बनाओ", "Type a topic first.": "पहले टॉपिक लिखो।",
    "Started: it goes online in about 25 minutes.": "शुरू हो गई: करीब 25 मिनट में ऑनलाइन होगी।",
    "Started: it goes online at the time you chose.": "शुरू हो गई: आपके चुने टाइम पर ऑनलाइन होगी।",
    "Started: it appears in the Waiting tab in about 25 minutes.": "शुरू हो गई: करीब 25 मिनट में 'तैयार रखी' टैब में दिखेगी।",
    "Started: it replaces that scheduled video and goes online at its time.": "शुरू हो गई: तय वीडियो की जगह उसी टाइम पर जाएगी।",
    "30 seconds": "30 सेकंड", "40 seconds": "40 सेकंड", "50 seconds": "50 सेकंड", "1 min": "1 मिनट", "2 min": "2 मिनट", "3 min": "3 मिनट",
    # waiting
    "Ready, not posted yet": "तैयार है, अभी पोस्ट नहीं हुई",
    "These go online by themselves at their time. You can also post now, change the time, or delete.":
        "ये अपने टाइम पर खुद ऑनलाइन हो जाएँगी। चाहें तो अभी पोस्ट करें, टाइम बदलें या हटा दें।",
    "Nothing waiting.": "कुछ भी रुका नहीं है।", "Upload now": "अभी अपलोड करो", "Delete": "हटाओ", "Change time": "टाइम बदलो",
    "Reschedule": "टाइम बदलो", "Post now": "अभी पोस्ट करो",
    # settings (shared)
    "Use it like an app": "ऐप की तरह चलाओ", "Add to Home screen": "होम स्क्रीन पर जोड़ें", "Add to Home Screen": "होम स्क्रीन पर जोड़ें",
    "Remove": "हटाओ", "+ Add a time": "+ टाइम जोड़ो", "Save": "सेव करो", "Curious With Why": "Curious With Why",
    "At each time one video goes online on the channel chosen in its row (India time).": "हर टाइम पर एक वीडियो उस लाइन में चुने चैनल पर जाएगी (भारत का टाइम)।",
    "Curious With Why: Facts": "Curious With Why: फैक्ट", "Curious Updater: BGMI News": "Curious Updater: BGMI न्यूज़",
    "Neeraj: BGMI News": "नीरज: BGMI न्यूज़", "Photo posts a day": "दिन की फोटो पोस्ट",
    "+ Add a post time": "+ पोस्ट का टाइम जोड़ो", "Unknown fact": "अनजाना फैक्ट", "Latest & upcoming": "नया और आने वाला",
    "What the videos are about": "वीडियो किस बारे में हों", "Which news": "कौन-सी खबरें", "Any top news": "कोई भी बड़ी खबर",
    "The biggest news in India right now, on any subject.": "भारत की अभी की सबसे बड़ी खबर, किसी भी विषय पर।",
    "News on my subjects": "मेरे विषयों की खबरें", "News videos a day (at most)": "दिन की न्यूज़ वीडियो (ज़्यादा से ज़्यादा)",
    "Off": "बंद", "News from": "कितनी ताज़ा खबर", "Today + what is coming": "आज की + आने वाली", "Only today": "सिर्फ आज की",
    "Only news from the last 24 hours.": "सिर्फ पिछले 24 घंटे की खबरें।", "Your subjects": "आपके विषय",
    "A topic is never used twice.": "एक टॉपिक दोबारा नहीं आएगा।", "More settings": "और सेटिंग",
    "(you can leave these as they are)": "(इन्हें ऐसे ही छोड़ सकते हैं)", "How early to make each video": "वीडियो कितनी पहले बने",
    "The video is made this long before its time and goes online exactly on time. 2 hours is good.":
        "वीडियो इतनी पहले बनेगी और ठीक टाइम पर ऑनलाइन जाएगी। 2 घंटे ठीक है।",
    "Delete old records after": "पुराना रिकॉर्ड कब हटे", "Clean up now": "अभी साफ़ करो", "(not needed, it happens by itself)": "(ज़रूरत नहीं, खुद होता है)",
    "Old records are cleaned every night. Your videos on YouTube, Facebook and Instagram are never deleted.":
        "पुराना रिकॉर्ड हर रात साफ़ होता है। YouTube, Facebook और Instagram की वीडियो कभी नहीं हटतीं।",
    "Main channel: Facts & stories": "मेन चैनल: फैक्ट और कहानी", "(the times above)": "(ऊपर वाले टाइम)",
    "Global channel (Curious Updater): BGMI News": "BGMI न्यूज़ चैनल (Curious Updater)",
    "Neeraj asks for one more video a day": "नीरज दिन की एक और वीडियो माँग रहा है", "Approve": "हाँ, दे दो", "Decline": "नहीं",
    "Saved. The new times start within 15 minutes.": "सेव हो गया। नए टाइम 15 मिनट में चालू होंगे।",
    "Saved.": "सेव हो गया।",
    # Neeraj's settings
    "Ask for this extra time": "ये एक्स्ट्रा टाइम माँगो", "At": "टाइम",
    "Sent. You will see the new limit here once it is approved.": "भेज दिया। मंज़ूरी मिलते ही नई लिमिट यहाँ दिखेगी।",
    "Videos made with this setup, uploaded only to Neeraj's YouTube channel.": "ये वीडियो सिर्फ नीरज के YouTube चैनल पर जाती हैं।",
    "At each time one video goes online on Neeraj's channel (India time). These times are part of the day's videos made by this setup: keep 20 minutes or more from the other times.":
        "हर टाइम पर आपके चैनल पर एक वीडियो जाएगी (भारत का टाइम)। दूसरे टाइम से कम से कम 20 मिनट का फ़ासला रखें।",
    # posts, music, problems
    "Photo posts": "फोटो पोस्ट", "Show it to me first": "पहले मुझे दिखाओ", "Post it at once": "सीधे पोस्ट करो",
    "Make the post": "पोस्ट बनाओ", "About 5 minutes.": "करीब 5 मिनट।", "Coming": "आने वाली", "Recent posts": "हाल की पोस्ट",
    "It waits below; press Post when you like it.": "ये नीचे रुकेगी; पसंद आए तो पोस्ट दबाएँ।",
    "Background music": "पीछे का म्यूज़िक", "Add a song": "गाना जोड़ो", "Category": "किस्म", "Upload": "अपलोड करो",
    "How it feels (optional)": "कैसा लगता है (चाहें तो)", "Up to 25 MB. Only the first 2 minutes are used.": "25 MB तक। सिर्फ पहले 2 मिनट काम आते हैं।",
    "Problems of the last 7 days. Each one was also sent to your email.": "पिछले 7 दिन की दिक्कतें। हर एक आपकी ईमेल पर भी गई है।",
    "No problems.": "कोई दिक्कत नहीं।",
    "Sent for approval. It is made as soon as it is approved.": "मंज़ूरी के लिए भेज दिया। मंज़ूरी मिलते ही बनेगी।",
    "Waiting for approval": "मंज़ूरी का इंतज़ार", "Requests": "माँगें", "No requests.": "कोई माँग नहीं।",
    "What Neeraj asked for. Nothing happens until you approve it.": "नीरज ने क्या माँगा। आपकी मंज़ूरी के बिना कुछ नहीं होगा।",
    "Approve: make it": "हाँ, बना दो", "Neeraj is waiting for you:": "नीरज आपका इंतज़ार कर रहा है:",
    "Declined.": "मना कर दिया।",
    "Approved: the video is being made for Neeraj's channel (about 25 minutes).": "मंज़ूर: नीरज के चैनल की वीडियो बन रही है (करीब 25 मिनट)।",
    "This page is not part of Neeraj's dashboard.": "ये पेज आपके डैशबोर्ड में नहीं है।",
    "YouTube, Facebook": "YouTube, Facebook", "Android (Chrome): tap": "Android (Chrome): ऊपर", "at the top, or menu ⋮ →": "दबाएँ, या मेन्यू ⋮ →",
    "iPhone (Safari): tap Share": "iPhone (Safari): शेयर दबाएँ", "Neeraj": "नीरज", "Curious Updater": "Curious Updater",
    ": Facts & stories on YouTube, Facebook and Instagram.": ": फैक्ट और कहानी, YouTube, Facebook और Instagram पर।",
    ": BGMI News on his YouTube channel (movies south), never a story another channel already used.":
        ": उसके YouTube चैनल पर BGMI न्यूज़, जो खबर दूसरे चैनल पर आ चुकी वो नहीं।",
    ": a BGMI News video at that time; its other news videos come by themselves as the news comes in (set below). Keep 20 minutes or more between two times. Your channels share about 6 YouTube uploads a day; Neeraj's channel has its own 6.":
        ": उस टाइम पर BGMI न्यूज़ वीडियो; बाकी न्यूज़ वीडियो खबर आते ही खुद बनती हैं (नीचे सेट करें)। दो टाइम के बीच 20 मिनट या ज़्यादा रखें। आपके चैनल दिन में करीब 6 अपलोड बाँटते हैं; नीरज के चैनल के अपने 6 हैं।",
    "At each time one photo post (a real photo with a few Hindi lines and your logo) goes on Facebook and Instagram.":
        "हर टाइम पर एक फोटो पोस्ट (असली फोटो, कुछ हिंदी लाइनें और आपका लोगो) Facebook और Instagram पर जाएगी।",
    ": a surprising fact few people know.": ": ऐसा फैक्ट जो कम लोग जानते हैं।",
    ": what is new or coming soon. Posts go on the main channel's Facebook and Instagram. Remove every time to stop the posts.":
        ": जो नया है या जल्द आने वाला है। पोस्ट मेन चैनल के Facebook और Instagram पर जाती हैं। पोस्ट बंद करनी हो तो सारे टाइम हटा दें।",
    "Each video picks the hottest news from your subjects below. Videos take turns between subjects. Write them with commas in between.":
        "हर वीडियो नीचे लिखे विषयों की सबसे गरम खबर लेगी, बारी-बारी से। विषय कॉमा लगाकर लिखें।",
    "No fixed times: every 30 minutes the news on your subjects is checked and a video is made as soon as there is a good story, on the Global channel (Curious Updater) and its Facebook Page. Breaking news goes at once; other stories are spread over the day (none at night). You get an email for each video.":
        "कोई तय टाइम नहीं: खबरें बार-बार देखी जाती हैं और अच्छी खबर मिलते ही BGMI न्यूज़ चैनल (Curious Updater) और उसके Facebook पेज पर वीडियो बनती है। ब्रेकिंग न्यूज़ तुरंत, बाकी दिन भर में (रात में नहीं)। हर वीडियो की ईमेल आती है।",
    "The latest news (the last 36 hours) and news about upcoming matches, launches and events (default).":
        "ताज़ा खबरें (पिछले 36 घंटे) और आने वाले मैच, लॉन्च और इवेंट की खबरें।",
    "Deletes records older than 1 day right now. Uploaded videos stay.": "1 दिन से पुराना रिकॉर्ड अभी हटाता है। अपलोड हुई वीडियो रहती हैं।",
    "News transition sounds": "न्यूज़ बदलने की आवाज़ें",
    "A real photo with a few Hindi lines and your logo, on Facebook and Instagram. The times are in Settings.":
        "असली फोटो, कुछ हिंदी लाइनें और आपका लोगो, Facebook और Instagram पर। टाइम सेटिंग में हैं।",
}

PLACEHOLDERS = {
    "e.g. Virat Kohli's best match ever": "जैसे: विराट कोहली का सबसे अच्छा मैच",
    "Points to say, how to end it... or your own full script": "क्या बोलना है, कैसे खत्म करना है... या अपनी पूरी स्क्रिप्ट",
    "Why (optional)": "क्यों (चाहें तो)", "Topic (optional), e.g. black holes, ISRO, octopus": "टॉपिक (चाहें तो), जैसे ISRO",
}

# texts with numbers or names in them
PATTERNS = [
    (r"^Online, (\d+) min late$", r"ऑनलाइन, \1 मिनट देर से"),
    (r"^Your limit: (\d+) videos a day$", r"आपकी लिमिट: दिन की \1 वीडियो"),
    (r"^Videos a day: (\d+) of (\d+)$", r"दिन की वीडियो: \2 में से \1"),
    (r"^Videos a day:$", "दिन की वीडियो:"),
    (r"^Photo posts a day: (\d+)$", r"दिन की फोटो पोस्ट: \1"),
    (r"^You may use up to (\d+) times a day \(fewer is fine\)\. For more, ask below: when it is approved, your limit goes up by one\.$",
     r"आप दिन में \1 टाइम तक रख सकते हैं (कम भी चलेगा)। ज़्यादा चाहिए तो नीचे माँगें: मंज़ूरी मिलने पर लिमिट एक बढ़ जाएगी।"),
    (r"^Your request for one more video a day(?: at (\d\d:\d\d))? is waiting for approval\.$", r"आपकी एक और वीडियो (\1) की माँग मंज़ूरी के लिए रुकी है।"),
    (r"^Tomorrow (\d\d:\d\d)$", r"कल \1"), (r"^Today (\d\d:\d\d)$", r"आज \1"),
    (r"^(\d) hours? before$", r"\1 घंटे पहले"), (r"^(\d) days?$", r"\1 दिन"),
    (r"^(\d) min (\d+) s$", r"\1 मिनट \2 सेकंड"),
    (r"^videos posted · (\d+) failed$", r"वीडियो पोस्ट हुई · \1 फेल"),
    (r"^Your video · (.+)$", r"आपकी वीडियो · \1"),
    (r"^at (\d\d:\d\d) on (.+)$", r"\1 बजे \2 पर"),
    (r"^(.*) · refreshes every 2 min ·$", r"\1 · हर 2 मिनट में ताज़ा ·"),
    (r"^Next video goes online (.+) IST\.$", r"अगली वीडियो \1 को ऑनलाइन होगी।"),
    (r"^(.*)Next video goes online (.+) IST\.$", r"\1 अगली वीडियो \2 को ऑनलाइन होगी।"),
    (r"^(.+) · News videos$", None),  # page title: its first part is translated on its own
    (r"^Approved: (.+)$", r"मंज़ूर: \1"),
]
_PATTERNS = [(re.compile(p), r) for p, r in PATTERNS]


def _word(text: str) -> str:
    core = " ".join(text.split())
    if not core:
        return text
    if core in HI:
        out = HI[core]
    else:
        out = None
        for rx, rep in _PATTERNS:
            m = rx.match(core)
            if m:
                out = (_word(m[1]) + " · " + HI["News videos"]) if rep is None else m.expand(rep)
                break
        if out is None:
            return text
    lead, trail = text[:len(text) - len(text.lstrip())], text[len(text.rstrip()):]
    return lead + out + trail


def translate(page: str) -> str:
    """The page with its fixed English texts in easy Hindi."""
    parts = re.split(r"(<script\b.*?</script>|<style\b.*?</style>|<svg\b.*?</svg>|<textarea\b.*?</textarea>)", page, flags=re.S | re.I)
    for i in range(0, len(parts), 2):
        chunk = re.sub(r"(^|>)([^<>]+)(?=<|$)", lambda m: m[1] + _html.escape(_word(_html.unescape(m[2])), quote=False), parts[i])
        chunk = re.sub(r'placeholder="([^"]*)"', lambda m: 'placeholder="' + _html.escape(
            PLACEHOLDERS.get(_html.unescape(m[1]), _html.unescape(m[1]))) + '"', chunk)
        parts[i] = chunk
    return "".join(parts).replace('<html lang="en"', '<html lang="hi"')
