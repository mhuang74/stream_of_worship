// Marketing site copy — extracted from the webapp's i18n bundles (issue #213).
// Plain typed two-locale dictionary; no bundle infrastructure needed.
// Translations are Traditional Chinese (繁體中文). The brand "Stream of
// Worship" and product names (AirPlay, Apple TV, Chromecast) remain verbatim
// in both locales.

export const MESSAGES = {
  en: {
    "brand.name": "Stream of Worship",
    "nav.main.ariaLabel": "Main navigation",
    "nav.language.ariaLabel": "Switch language",
    "nav.language.en": "English",
    "nav.language.zhHant": "繁體中文",
    "nav.signIn": "Sign in",
    "nav.register": "Create account",
    "nav.about": "About",
    "nav.changelog": "Changelog",

    "home.signedOut.heroTag": "For small group worship leaders",
    "home.signedOut.heroTitleLead": "Let one song lead into the next.",
    "home.signedOut.heroTitleAccent": "Stay in the moment.",
    "home.signedOut.heroDescription":
      "When your small group is deep in worship, let the music carry you into the next song. Shape the handoffs in your set, then make one lyrics video everyone can sing along to.",
    "home.arrangement.title": "Arrangement Editor",
    "home.arrangement.description":
      "Choose Arrange on a song in your songset. Trim intros and outros, reorder or repeat sections, and preview how one song leads into the next before you make the lyrics video.",
    "home.arrangement.transitionsTitle": "Generated Transitions",
    "home.arrangement.transitionsDescription":
      "Trim one song’s outro and skip the next song’s intro. A short instrumental passage can carry your group from one song’s chorus into the next song’s verse without a silent gap.",
    "home.arrangement.sample": "Hear an arranged songset",
    "home.arrangement.sampleDescription":
      "Play a lyrics video from an earlier render of this songset. No sign-in needed.",
    "home.arrangementDemo.original": "Source sections",
    "home.arrangementDemo.arranged": "Arranged handoff",
    "home.arrangementDemo.caption":
      "Excerpts from Friday Worship – Arranged. Repeat the first bridge, then enter the next song at its pre-chorus.",
    "home.arrangementDemo.bridge": "Bridge 1",
    "home.arrangementDemo.repeatedBridge": "Bridge 1 repeat",
    "home.arrangementDemo.laterBridges": "Bridges 2–3",
    "home.arrangementDemo.choruses": "Chorus ×3",
    "home.arrangementDemo.opening": "Opening",
    "home.arrangementDemo.verse1": "Verse 1",
    "home.arrangementDemo.verse2": "Verse 2",
    "home.arrangementDemo.preChorus": "Pre-chorus",
    "home.arrangementDemo.cut": "Cut",
    "home.arrangementDemo.play": "Play",
    "home.arrangementDemo.playing": "Playing…",
    "home.arrangementDemo.replay": "Replay",
    "home.signedOut.ctaPrimary": "Get started free",
    "home.signedOut.ctaSecondary": "Sign in",
    "home.signedOut.ctaFooter": "Free ready-to-worship songsets · No credit card required",
    "home.signedOut.ctaAccountLink": "Create a free account",
    "home.signedOut.songsets.emailLabel": "Email address",
    "home.signedOut.songsets.placeholder": "miriam@tambourine.org",
    "home.signedOut.songsets.submit": "Get free songsets",
    "home.signedOut.songsets.submitting": "Sending…",
    "home.signedOut.songsets.success":
      "Thanks! Check your inbox — your first ready-to-worship songset is on its way.",
    "home.signedOut.songsets.invalidEmail": "Please enter a valid email address.",
    "home.signedOut.songsets.error":
      "Something went wrong. Please try again later.",
    "home.signedOut.featuresTitle":
      "Everything your small group needs to worship without interruption",
    "home.signedOut.featuresDescription":
      "From picking songs to casting the lyrics video, Stream of Worship handles the technical details so your group's worship never has to pause.",
    "home.signedOut.feature.build": "Build your set",
    "home.signedOut.feature.buildDesc":
      "Curate songs from a catalog of 300+ worship songs. Reorder, adjust keys, and shape your set before you render.",
    "home.signedOut.feature.render": "Render lyrics video",
    "home.signedOut.feature.renderDesc":
      "Generate a synchronized lyrics video with your choice of template, resolution, and fonts — plus the audio mix for your group.",
    "home.signedOut.feature.cast": "Cast to the TV",
    "home.signedOut.feature.castDesc":
      "Send the lyrics video to your TV so everyone in your small group can follow along — worship never has to stop.",
    "home.signedOut.howItWorksTitle": "How it works",
    "home.signedOut.step1": "Pick your songs",
    "home.signedOut.step1Desc": "Browse the catalog and add songs to a songset.",
    "home.signedOut.step2": "Arrange and preview",
    "home.signedOut.step2Desc": "Shape each song and listen to the handoff into the next one.",
    "home.signedOut.step3": "Make the lyrics video",
    "home.signedOut.step3Desc": "Generate one video with synchronized lyrics for the whole songset.",
    "home.signedOut.step4": "Cast to the TV",
    "home.signedOut.step4Desc":
      "Play the lyrics video on your TV so the whole group can sing along.",
    "home.signedOut.ctaBottomTitle":
      "Ready to lead small group worship without interruption?",
    "home.signedOut.ctaBottomDesc":
      "Join the worship leaders casting their lyrics with Stream of Worship — and get free ready-to-worship songsets in your inbox.",
    "home.signedOut.demoTitle": "See the Arrangement Editor in action",
    "home.signedOut.demoDescription":
      "Repeat a bridge, start the next song at the pre-chorus, and hear how they flow together. Then make one lyrics video for the whole set.",
    "home.signedOut.demoWebapp": "Webapp demo",
    "home.signedOut.demoAnimation": "Animated overview",
    "home.signedOut.demoPlay": "Play video",
    "home.signedOut.demoRetry": "Try playback again",
    "home.signedOut.demoError": "The demo couldn’t play.",
    "home.signedOut.demoCaptions": "English",
    "home.signedOut.demoRegister": "Build your worship set",

    "about.heroTitle": "Built for small group worship leaders",
    "about.heroDescription":
      "Stream of Worship exists because leading small group worship shouldn't mean fumbling between YouTube videos and praying the Wi-Fi holds.",
    "about.whyTitle": "Why I built this",
    "about.whyPara1":
      "I noticed a lack of tools for small group leaders—especially for Mandarin worship. We love our worship songs, but we don't have many options for lyrics videos.",
    "about.whyPara2":
      "Some of my fondest memories from living in Shanghai came from joining and serving in a Taiwanese home church. There I grew to appreciate and love Mandarin worship songs from Stream of Praise (sop.org). Their songs brought me closer to His Presence.",
    "about.whyPara3":
      "But every time I led small group worship, I faced the same problem: playing SOP worship lyrics videos from YouTube meant dealing with interruptions between songs and unreliable network in the middle of worship. The awkward pauses broke the flow. The dead silences when the connection dropped broke the moment. I wanted worship to flow.",
    "about.whatTitle": "What this tool does",
    "about.whatPara1":
      "Stream of Worship strings your songs into one seamless set, renders a synchronized lyrics video, and casts it to the TV—so your small group can worship together without awkward interruptions.",
    "about.whatPara2":
      "No more fumbling between tracks. No more praying the Wi-Fi holds. Pick your songs, render the video, cast to the screen, and worship flows from song to song.",
    "about.ctaTitle": "Ready to lead worship without interruption?",
    "about.ctaDescription": "May the Holy Spirit flow",

    "docs.heroTitle": "Casting & AirPlay",
    "docs.heroDescription":
      "Why casting isn't available from iPhone and iPad browsers, and how to play on a TV today.",
    "docs.airplay.title": "AirPlay from iPhone / iPad",
    "docs.airplay.p1":
      "Browsers on iOS (Safari, Chrome, Firefox) don't support casting to Chromecast, so the \"Send to TV\" button can't connect to a Chromecast from the web app on an iPhone or iPad.",
    "docs.airplay.p2":
      "Direct AirPlay from the web app isn't supported yet — the native iOS app (in development) will add proper AirPlay support.",
    "docs.airplay.workaroundTitle": "How to watch on a TV today",
    "docs.airplay.workaround.1":
      "Screen Mirroring: on your iPhone or iPad, open Control Center → Screen Mirroring, choose your Apple TV or AirPlay-compatible TV, then play the songset in Stream of Worship. Mirroring sends both video and audio to the TV.",
    "docs.airplay.workaround.2":
      "Cast from another device: open Stream of Worship in Chrome on Android, or Chrome / Edge on a computer, and use Send to TV with your Chromecast or Google TV streamer.",
    "docs.airplay.workaround.3":
      "HDMI cable: connect your device to the TV with an HDMI adapter and play the songset.",
  },
  "zh-Hant": {
    "brand.name": "Stream of Worship",
    "nav.main.ariaLabel": "主要導覽",
    "nav.about": "關於",
    "nav.changelog": "更新紀錄",
    "nav.language.ariaLabel": "切換語言",
    "nav.language.en": "English",
    "nav.language.zhHant": "繁體中文",
    "nav.signIn": "登入",
    "nav.register": "建立帳號",

    "home.signedOut.heroTag": "為小組敬拜主領而設",
    "home.signedOut.heroTitleLead": "讓詩歌一首接一首，",
    "home.signedOut.heroTitleAccent": "讓敬拜繼續下去。",
    "home.signedOut.heroDescription":
      "當小組正專注敬拜，讓音樂帶著大家唱進下一首。編排詩歌之間的銜接，把整份歌單做成一部歌詞影片，讓大家一起跟著唱。",
    "home.arrangement.title": "歌曲編排",
    "home.arrangement.description":
      "在敬拜歌單裡選擇歌曲的「編排」，就能裁剪前奏和尾奏、調整段落順序或重複段落。先試聽兩首歌怎麼接，再製作歌詞影片。",
    "home.arrangement.transitionsTitle": "生成轉場",
    "home.arrangement.transitionsDescription":
      "剪掉上一首的尾奏、跳過下一首的前奏後，可以用一小段純器樂把上一首的副歌接到下一首的主歌。音樂不中斷，大家也能順勢唱進下一首。",
    "home.arrangement.sample": "試聽編排後的敬拜歌單",
    "home.arrangement.sampleDescription":
      "這是這份歌單先前輸出的歌詞影片，可直接播放，無須登入。",
    "home.arrangementDemo.original": "原始段落",
    "home.arrangementDemo.arranged": "編排後的銜接",
    "home.arrangementDemo.caption":
      "摘自「Friday Worship – Arranged」歌單的兩首歌。重複第一段橋段，再從下一首的預副歌接入。",
    "home.arrangementDemo.bridge": "橋段 1",
    "home.arrangementDemo.repeatedBridge": "重複橋段 1",
    "home.arrangementDemo.laterBridges": "橋段 2–3",
    "home.arrangementDemo.choruses": "副歌 ×3",
    "home.arrangementDemo.opening": "前奏",
    "home.arrangementDemo.verse1": "主歌 1",
    "home.arrangementDemo.verse2": "主歌 2",
    "home.arrangementDemo.preChorus": "預副歌",
    "home.arrangementDemo.cut": "剪掉",
    "home.arrangementDemo.play": "播放",
    "home.arrangementDemo.playing": "播放中…",
    "home.arrangementDemo.replay": "重播",
    "home.signedOut.ctaPrimary": "免費開始使用",
    "home.signedOut.ctaSecondary": "登入",
    "home.signedOut.ctaFooter": "免費即用敬拜歌單 · 不用信用卡",
    "home.signedOut.ctaAccountLink": "免費建立帳號",
    "home.signedOut.songsets.emailLabel": "電子郵件地址",
    "home.signedOut.songsets.placeholder": "miriam@tambourine.org",
    "home.signedOut.songsets.submit": "訂閱免費歌單",
    "home.signedOut.songsets.submitting": "送出中…",
    "home.signedOut.songsets.success": "謝謝！請到信箱收信，你的第一份即用敬拜歌單正在寄送中。",
    "home.signedOut.songsets.invalidEmail": "請輸入有效的電子郵件地址。",
    "home.signedOut.songsets.error": "發生錯誤，請稍後再試。",
    "home.signedOut.featuresTitle": "小組敬拜不中斷，需要的都在這裡",
    "home.signedOut.featuresDescription":
      "從挑歌到投放歌詞影片，技術細節交給 Stream of Worship，你專心帶敬拜就好。",
    "home.signedOut.feature.build": "建立敬拜歌單",
    "home.signedOut.feature.buildDesc":
      "從 300 多首敬拜詩歌裡挑選喜歡的歌，重新排序、調整調性，排好自己的歌單再來渲染。",
    "home.signedOut.feature.render": "渲染歌詞影片",
    "home.signedOut.feature.renderDesc":
      "雲端生成同步歌詞影片，範本、解析度、字型都能自己選——還有你需要的音訊混音。",
    "home.signedOut.feature.cast": "投放到電視",
    "home.signedOut.feature.castDesc":
      "把歌詞影片送到電視上，大家抬頭跟著唱就好——敬拜不會再斷掉。",
    "home.signedOut.howItWorksTitle": "怎麼用",
    "home.signedOut.step1": "挑歌",
    "home.signedOut.step1Desc": "從詩歌庫裡挑喜歡的歌，加進敬拜歌單。",
    "home.signedOut.step2": "編排與試聽",
    "home.signedOut.step2Desc": "調整每首歌的段落，試聽歌曲之間的銜接。",
    "home.signedOut.step3": "製作歌詞影片",
    "home.signedOut.step3Desc": "將整份歌單製作成一部歌詞和音樂同步的影片。",
    "home.signedOut.step4": "投放到電視",
    "home.signedOut.step4Desc": "在電視上播放歌詞影片，讓整個小組一起跟唱。",
    "home.signedOut.ctaBottomTitle": "準備好安心帶敬拜了嗎？",
    "home.signedOut.ctaBottomDesc": "與使用 Stream of Worship 的敬拜主領同行，並免費收到寄到信箱的即用敬拜歌單。",
    "home.signedOut.demoTitle": "用編排編輯器調整敬拜歌單",
    "home.signedOut.demoDescription":
      "把橋段再唱一次，讓下一首從預副歌接進來，再試聽兩首歌怎麼銜接。最後把整份歌單做成一部歌詞影片。",
    "home.signedOut.demoWebapp": "網頁版操作示範",
    "home.signedOut.demoAnimation": "動畫導覽",
    "home.signedOut.demoPlay": "播放影片",
    "home.signedOut.demoRetry": "重新播放",
    "home.signedOut.demoError": "目前無法播放示範影片。",
    "home.signedOut.demoCaptions": "繁體中文",
    "home.signedOut.demoRegister": "編排自己的敬拜歌單",

    "about.heroTitle": "為小組敬拜主領而打造",
    "about.heroDescription":
      "Stream of Worship 會存在，是因為帶小組敬拜不該等於在 YouTube 影片之間手忙腳亂，還要一路祈禱網路別斷線。",
    "about.whyTitle": "為什麼做這個工具",
    "about.whyPara1":
      "我發現市面上很少有為小組敬拜設計的工具。我們都很愛中文詩歌，但小組敬拜的選擇就只有放 YouTube 的歌詞影片，不然就是自己花時間校對歌詞、做影片。",
    "about.whyPara2":
      "我住上海那幾年最開心的回憶，來自一個台灣的家庭教會。在那裡我慢慢認識、也愛上讚美之泉（sop.org）的繁體中文詩歌，那些歌陪我度過了無數次聚會。",
    "about.whyPara3":
      "但每次帶小組敬拜，我都遇到同樣的問題：在 YouTube 播讚美之泉的歌詞影片，詩歌之間會有間斷，敬拜到一半網路還可能斷線。尷尬的停頓打斷了敬拜的流暢，斷線時的死寂更讓當下的氛圍整個空掉。我希望敬拜可以一直流暢地進行下去。",
    "about.whatTitle": "這個工具在做什麼",
    "about.whatPara1":
      "Stream of Worship 把你的詩歌串成一場不中斷的敬拜，渲染同步歌詞影片，再投放到電視——讓你們一起敬拜，不再有尷尬的間斷。",
    "about.whatPara2":
      "不用再在詩歌之間手忙腳亂，也不用祈禱網路撐得住。挑好詩歌、渲染影片、投放到螢幕，敬拜就這樣一首接一首唱下去。",
    "about.ctaTitle": "準備好讓敬拜不中斷了嗎？",
    "about.ctaDescription": "願聖靈自由運行",

    "docs.heroTitle": "投放與 AirPlay",
    "docs.heroDescription":
      "為什麼 iPhone 和 iPad 的網頁版沒辦法直接投放到電視？這頁整理了現在就能在電視上播放的方法。",
    "docs.airplay.title": "從 iPhone / iPad 用 AirPlay",
    "docs.airplay.p1":
      "iPhone 和 iPad 上的瀏覽器（Safari、Chrome、Firefox 都一樣）不支援投放到 Chromecast，所以在網頁版按「投放到電視」是連不上的。",
    "docs.airplay.p2":
      "想在電視上直接用 AirPlay，目前網頁版還做不到——之後的 iOS 版 App（開發中）會加入完整的 AirPlay 功能。",
    "docs.airplay.workaroundTitle": "現在就能在電視上播放的方法",
    "docs.airplay.workaround.1":
      "螢幕鏡像輸出：在 iPhone 或 iPad 打開控制中心 →「螢幕鏡像輸出」，選擇你的 Apple TV 或支援 AirPlay 的電視，再回到 Stream of Worship 播放敬拜歌單。畫面和聲音都會一起送到電視。",
    "docs.airplay.workaround.2":
      "改用其他裝置投放：在 Android 手機的 Chrome，或電腦上的 Chrome / Edge 開啟 Stream of Worship，就能用「投放到電視」連上 Chromecast 或 Google TV。",
    "docs.airplay.workaround.3":
      "HDMI 線：用 HDMI 轉接器把裝置接到電視，就可以直接播放敬拜歌單。",
  },
} as const;

export type Locale = keyof typeof MESSAGES;
export type MessageKey = keyof (typeof MESSAGES)["en"];

/** Pure lookup — both locale maps are compile-checked to share the same keys. */
export function t(locale: Locale, key: MessageKey): string {
  return MESSAGES[locale][key];
}
