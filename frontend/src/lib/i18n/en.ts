import type { Message } from "./i18n.svelte";

// English catalog. One flat object; keys are `<fileStem>.<purpose>` where
// fileStem is the source file in lowerCamelCase. Groups follow sweep order.
export const en = {
  "parked.title": "TunaTale is running on your laptop",
  "parked.body": "This copy is parked so nothing studied here gets lost. Continue here:",
  // LessonPlayer.svelte
  "lessonPlayer.keyPhrases": "Key Phrases",
  "lessonPlayer.dialogue": "Dialogue",
  "lessonPlayer.drill": "Drill",
  "lessonPlayer.role": "Role",
  "lessonPlayer.role.title": "Whose lines you say. Tap for the next character.",
  "lessonPlayer.role.englishTitle": "Cue your lines with their English instead of the line before",
  "lessonPlayer.role.names": "Names",
  "lessonPlayer.role.namesTitle":
    "Hear each speaker's name before their turn, your own as the signal to speak",
  "lessonPlayer.role.pass": "Take a Role",
  // A dialogue's described speakers (tunatale-h0q3.101): the lesson's own label is the
  // English, so speakerLabel() finds the key by it. Proper names have no key.
  "speaker.driver": "The driver",
  "speaker.dodongsWife": "Dodong's wife",
  "speaker.maid": "The maid",
  "speaker.womanAtTheDoor": "The woman at the door",
  "speaker.womanOnThePhone": "The woman on the phone",
  "speaker.mrAbaya": "Mr. Abaya",
  "speaker.mrGamelo": "Mr. Gamelo",
  "speaker.drFernandez": "Dr. Fernandez",
  "lessonPlayer.sectionLine.drill": "Drill {n} of {total}",
  "lessonPlayer.play": "Play",
  "lessonPlayer.pause": "Pause",
  "lessonPlayer.seek": "Seek",
  "lessonPlayer.rewind10s": "Rewind 10s",
  "lessonPlayer.forward10s": "Forward 10s",
  "lessonPlayer.restartSection": "Restart section",
  "lessonPlayer.previousSentence": "Previous sentence",
  "lessonPlayer.repeatCurrent": "Repeat current",
  "lessonPlayer.repeat": "Repeat",
  "lessonPlayer.nextSentence": "Next sentence",
  "lessonPlayer.nextSection": "Next section",
  "lessonPlayer.speed.label": "Speed",
  "lessonPlayer.speed.natural": "Natural",
  "lessonPlayer.speed.short": "Enun",
  "lessonPlayer.speed.naturalTitle": "Natural speed",
  "lessonPlayer.speed.enunciatedTitle": "Enunciated",
  "lessonPlayer.speed.x09Title": "Enunciated, 0.9× speed",
  "lessonPlayer.speed.x08Title": "Enunciated, 0.8× speed",
  "lessonPlayer.english.label": "English",
  "lessonPlayer.english.after": "After",
  "lessonPlayer.english.before": "Before",
  "lessonPlayer.captions.label": "Captions",
  "lessonPlayer.captions.blurred": "Blurred",
  "lessonPlayer.captions.visible": "Visible",
  "lessonPlayer.on": "On",
  "lessonPlayer.off": "Off",
  "lessonPlayer.handsFree.label": "Hands-free",
  "lessonPlayer.handsFree.title":
    "Plays the lesson in order without input — key phrases, natural, enunciated, then English after. The ⏮ ⏭ headphone / car buttons step by sentence and ⏪ ⏩ step by section. Repeat plays this lesson again instead of moving on. Long-press to choose the passes.",
  "lessonPlayer.handsFree.repeat": "Repeat",
  "lessonPlayer.handsFree.passesTitle": "Hands-free plays",
  "lessonPlayer.handsFree.passesAlways": "Key phrases and the drill always play.",
  "lessonPlayer.handsFree.passesOneOn": "At least one stays on.",
  "lessonPlayer.handsFree.passesOff": "Off: {passes}",

  // Transcript.svelte
  "transcript.cancel": "Cancel",
  "transcript.keyPhrases": "Key Phrases",
  "transcript.dialogue": "Dialogue",
  "transcript.narratorChip": "N",
  "transcript.narrator": "Narrator",
  "transcript.howToUse": "How to use the transcript",
  "transcript.helpInstructions":
    "Tap or hover a word/phrase to open its popover — grading and all other actions live there. Alt+hover a phrase for its individual words. Drag across words, or use Phrase… in a word's popover, to make a phrase card.",
  "transcript.legend.wordsLabel": "Words:",
  "transcript.legend.railsLabel": "Rails (understand / produce):",
  "transcript.legend.sample": "word",
  "transcript.legend.new": "New",
  "transcript.legend.due": "Due",
  "transcript.legend.skipped": "Skipped",
  // Both rails read "New" FIRST, because that is what the popover says for
  // either of them — the parenthetical explains the two bars without implying
  // two different learning states, which is the confusion this whole
  // alignment removed from the popover.
  "transcript.legend.noCard": "New (no card yet)",
  "transcript.legend.newCard": "New (card made)",
  "transcript.legend.learning": "Learning",
  "transcript.legend.known": "Half a year +",
  "transcript.translationFailed": "Translation failed. Check connection and try again.",
  "transcript.gradeUndo": "Undo ↩",

  "transcript.translationOptional": "translation (optional)",
  "transcript.translateWithAi": "Translate with AI",
  "transcript.create": "Add card",
  // The picking state of the phrase bar: the start word is in hand, the bar
  // asks for the last one (bd tunatale-1409).
  "transcript.tapLastWord": "Tap the last word of the phrase.",
  "transcript.greyedWordsTaken": "Greyed words already belong to a phrase.",

  // ReaderChips.svelte
  "readerChips.english": "English",
  "readerChips.recall": "Recall",
  "readerChips.off": "Off",
  "readerChips.idiomatic": "Idiomatic",
  "readerChips.literal": "Literal",
  "readerChips.both": "Both",
  "readerChips.blurred": "Blurred",
  "readerChips.recallHint": "Blur words due for production: recall each, then tap to check",

  // Tooltip.svelte
  "tooltip.cardTranslation": "card: {translation}",
  "tooltip.verbChart": "Verb chart ›",
  "tooltip.due": "Due",
  "tooltip.notDue": "Not Due",
  "tooltip.words": "Words…",
  "tooltip.phrase": "Phrase…",
  "tooltip.cloze": "Cloze…",
  "tooltip.createInflectionCard": "Inflect",
  "tooltip.differentMeaning": "Different meaning",
  "tooltip.makeProductionCard": "Make a production card",
  "tooltip.productionAsked": "Production card asked for: a sync will add it",
  "tooltip.unignore": "Un-ignore",
  "tooltip.ignore": "Ignore",
  "tooltip.known": "Known",
  "tooltip.unmarkKnown": "Un-mark known",
  "tooltip.reset": "Reset",
  "tooltip.more": "More…",
  "wordSpan.hiddenWord": "Hidden word, due for production — tap to reveal",

  // GradeButtons.svelte: the one grade control
  "grade.group": "Grade",
  "grade.again": "Again",
  "grade.hard": "Hard",
  "grade.good": "Good",
  "grade.easy": "Easy",

  // DrillCard.svelte
  "drillCard.playAudio": "Play audio",
  "drillCard.playWordAudio": "Play word audio",
  "drillCard.details": "Details",
  "drillCard.show": "Show",
  "drillCard.keyHint": "Space to flip · 1–4 to grade",
  "drillCard.also": "also {word}",

  // SoundsWrongSheet.svelte (tunatale-n4hj)
  "soundsWrong.button": "Sounds wrong?",
  "soundsWrong.title": "What's wrong with “{word}”?",
  "soundsWrong.introVoice":
    "The app's voice made this take. Tap what you heard wrong, all optional.",
  "soundsWrong.introForvo":
    "A person recorded this one on Forvo. A new take can come from another Forvo speaker or from the app's voice.",
  "soundsWrong.lettersLabel": "Tap the wrong sound",
  "soundsWrong.letterAria": "Letter {n}: {letter}",
  "soundsWrong.whatLabel": "What happened",
  "soundsWrong.heardLabel": "What I heard (optional)",
  "soundsWrong.label.stress": "Wrong stress",
  "soundsWrong.label.sound": "Wrong sound",
  "soundsWrong.label.twice": "Said twice",
  "soundsWrong.label.english": "Sounds English",
  "soundsWrong.label.wrong_word": "Wrong word",
  "soundsWrong.label.bad_recording": "Bad recording",
  "soundsWrong.label.other": "Other",
  "soundsWrong.newTake": "Get a new take",
  "soundsWrong.anotherSpeaker": "Another speaker",
  "soundsWrong.appVoice": "App's voice",
  "soundsWrong.cancel": "Cancel",
  "soundsWrong.drawing": "Drawing and checking a new take…",
  "soundsWrong.resultTitle": "New take for “{word}”",
  "soundsWrong.newLabel": "New take",
  "soundsWrong.newFromForvo": "Another Forvo speaker",
  "soundsWrong.newFromVoice": "The app's voice, checked",
  "soundsWrong.oldLabel": "Old take",
  "soundsWrong.oldNote": "Kept as the take you reported",
  "soundsWrong.playNew": "Play the new take",
  "soundsWrong.playOld": "Play the old take",
  "soundsWrong.keepNew": "Keep new",
  "soundsWrong.again": "Still wrong, again",
  "soundsWrong.keepOld": "Keep the old one",
  "soundsWrong.noOtherSpeaker": "Forvo has no other speaker for this word.",
  "soundsWrong.failed": "No new take: {detail}",
  "soundsWrong.close": "Close",

  // ImageEditModal.svelte
  "imageEditModal.ariaEditImage": "Edit image",
  "imageEditModal.title": "Edit Image",
  "imageEditModal.close": "Close",
  "imageEditModal.working": "Working…",
  "imageEditModal.sharedWith": "Saved — shared with card {id} “{text}”.",
  "imageEditModal.productionSuspended": "“{text}” production card suspended.",
  "imageEditModal.askLabel": "Same meaning or different use?",
  "imageEditModal.pictureShown":
    "Card {id} “{text}” already shows this picture. Do the two words mean the same?",
  "imageEditModal.sameMeaning": "Same meaning: share it",
  "imageEditModal.sameMeaningHint":
    "One of the two production cards is suspended, so the picture has one answer.",
  "imageEditModal.differentUse": "Different use: pick another",
  "imageEditModal.pickAnother": "Not saved. Pick a picture that tells the two words apart.",
  "imageEditModal.done": "Done",
  "imageEditModal.currentImage": "Current image",
  "imageEditModal.remove": "Remove",
  "imageEditModal.noImage": "No image",
  "imageEditModal.langeekCandidates": "LanGeek illustrations",
  "imageEditModal.langeekNone": "No LanGeek illustration for “{term}”",
  "imageEditModal.langeekUnavailable": "LanGeek unavailable — try again shortly",
  "imageEditModal.pixabayCandidates": "Pixabay candidates",
  "imageEditModal.searchQuery": "Search query",
  "imageEditModal.searching": "Searching…",
  "imageEditModal.search": "Search",
  "imageEditModal.noResults": "No results",
  "imageEditModal.pasteUrl": "Paste URL",
  "imageEditModal.set": "Set",
  "imageEditModal.uploadFile": "Upload file",
  "imageEditModal.rateLimited": "Rate limited — try again shortly",
  "imageEditModal.pixabayUnavailable": "Pixabay unavailable — try again shortly",
  "imageEditModal.fetchFailed": "Failed to fetch candidates",

  // ClozeSentenceModal.svelte
  "clozeModal.ariaDialog": "Cloze sentence",
  "clozeModal.title": "Cloze sentence — {text}",
  "clozeModal.close": "Close",
  "clozeModal.current": "Current",
  "clozeModal.proposed": "Proposed",
  "clozeModal.recommended": "recommended",
  "clozeModal.noCandidate":
    "No new sentence came back — try again, or edit the sentence below by hand.",
  "clozeModal.sentenceToStore": "Sentence to store",
  "clozeModal.hint":
    "Must contain “{text}”. The English and the sentence audio are regenerated for whatever you store; Anki is updated on the next sync.",
  "clozeModal.asking": "Asking…",
  "clozeModal.suggestAnother": "Suggest another",
  "clozeModal.suggestSentence": "Suggest a sentence",
  "clozeModal.cancel": "Cancel",
  "clozeModal.saving": "Saving…",
  "clozeModal.useThisSentence": "Use this sentence",
  "clozeModal.onlyFits": "Only “{text}” fits this blank.",
  "clozeModal.noVerdict": "The model gave no usable verdict on this blank.",
  "clozeModal.moreThanOne": "More than one word fits this blank.",
  "clozeModal.othersFit": {
    one: "{count} other word also fit: {list}",
    other: "{count} other words also fit: {list}",
  },

  // ManualStoryPanel.svelte
  "manualStory.copied": "Copied ✓",
  "manualStory.copyPrompt": "Copy story prompt",
  "manualStory.pasteStoryJson": "Paste story JSON here…",
  "manualStory.continueImported": "Continue to imported lesson →",
  "manualStory.importing": "Importing…",
  "manualStory.importBtn": "Import",
  "manualStory.confirmDelete": "Confirm delete",
  "manualStory.deleteDay": "Delete this day",

  // ReadListenToggle.svelte
  "readListenToggle.read": "Read",
  "readListenToggle.listen": "Listen",
  "readListenToggle.showPlayerControls": "Show player controls",
  "readListenToggle.hidePlayerControls": "Hide player controls",
  "readListenToggle.showControls": "Show controls",
  "readListenToggle.hideControls": "Hide controls",

  // ReadTabs.svelte, ReadOutline.svelte, ReadDrillSteps.svelte (tunatale-cs3p slice 3)
  "readTabs.aria": "Parts of this lesson",
  "readTabs.outline": "Outline",
  "readTabs.keyPhrases": "Key phrases",
  "readTabs.dialogue": "Dialogue",
  "readTabs.drill": "Drill",
  "readTabs.drillN": "Drill {n}",
  "readOutline.keyPhrases": { one: "{count} key phrase", other: "{count} key phrases" },
  "readOutline.dialogue": { one: "{count} line", other: "{count} lines" },
  "readOutline.drillHead": { one: "Drill {n} · {count} step", other: "Drill {n} · {count} steps" },
  "readOutline.ruleDrill": {
    one: "{count} word and its forms",
    other: "{count} words and their forms",
  },
  "readDrill.play": "Play this step",
  "readDrill.playModel": "Play the model sentence",
  "readDrill.reveal": "Show the answer",
  "readDrill.model": "Model",
  "readDrill.example": "Example",
  "readDrill.start": "Start from",

  // LlmActivityLog.svelte
  "llmActivity.heading": "LLM Activity",
  "llmActivity.mockMode": "Mock mode — LLM activity unavailable",
  "llmActivity.noActivity": "No LLM activity yet",
  "llmActivity.eventSummary": {
    one: "{count} event",
    other: "{count} events",
  },

  // ProposedBatch.svelte
  "proposedBatch.proposedDay": "Proposed: Day {start}",
  "proposedBatch.proposedDays": "Proposed: Days {start}–{end}",
  "proposedBatch.dayLabel": "Day {position}",
  "proposedBatch.commitBatch": "Commit batch",
  "proposedBatch.revise": "Revise",

  // PipelineCard.svelte
  "pipelineCard.pipeline": "Pipeline",
  "pipelineCard.day": "Day {position}",
  "pipelineCard.listen": "Listen →",
  "pipelineCard.retry": "Retry",
  "pipelineCard.renderProgress": "{percent}% · {done}/{total}",
  "pipelineCard.etaUnderMinute": "under a minute left",
  "pipelineCard.etaMinutes": "about {minutes} min left",

  // LessonSourcePanel.svelte
  "lessonSourcePanel.editSource": "Edit Source",
  "lessonSourcePanel.loadingSource": "Loading source…",
  "lessonSourcePanel.copyJson": "Copy JSON",
  "lessonSourcePanel.copyPromptForClaude": "Copy prompt for Claude",
  "lessonSourcePanel.copied": "Copied ✓",
  "lessonSourcePanel.pasteEditedJson": "Paste edited JSON here…",
  "lessonSourcePanel.invalidJson": "Invalid JSON — check the syntax and try again.",
  "lessonSourcePanel.importing": "Importing…",
  "lessonSourcePanel.import": "Import",

  // ConfirmDialog.svelte
  "confirmDialog.areYouSure": "Are you sure?",
  "confirmDialog.cancel": "Cancel",
  "confirmDialog.confirm": "Confirm",

  // TranscriptPlaceholder.svelte
  "transcriptPlaceholder.preparing": "Preparing word states… showing the dialogue meanwhile.",
  "transcriptPlaceholder.keyPhrases": "Key Phrases",
  "transcriptPlaceholder.dialogue": "Dialogue",

  // SyncButton.svelte
  "syncButton.title": "Sync TunaTale with AnkiWeb (Anki can stay open; changes reach AnkiDroid).",
  "syncButton.syncing": "Syncing…",
  "syncButton.syncWithAnkiWeb": "Sync with AnkiWeb",
  "syncButton.sync": "Sync",
  "syncButton.synced": "Synced with AnkiWeb",
  "syncButton.heldSentenceLines": {
    one: "{count} sentence line is not in Anki yet: the Anki collection has no “TT Sentence” note type. Add it with add_sentence_notetype (a full upload to AnkiWeb).",
    other:
      "{count} sentence lines are not in Anki yet: the Anki collection has no “TT Sentence” note type. Add it with add_sentence_notetype (a full upload to AnkiWeb).",
  },

  // PresetChangeBanner.svelte
  "presetChangeBanner.heading": "FSRS preset changed — due dates were NOT rescheduled",
  "presetChangeBanner.deck": "Deck: {name}",
  "presetChangeBanner.retention": "Desired retention: {old} → {new}",
  "presetChangeBanner.dueRatioMedian": "Median due/stability ratio: {old} → {new}",
  "presetChangeBanner.body":
    "The deck's scheduler parameters changed and Anki wrote no reschedule, so due dates no longer match the new stabilities. Reviews will drift out of range until the due dates are rescheduled.",
  "presetChangeBanner.dismiss": "Dismiss",

  // RateLimitWidget.svelte
  "rateLimitWidget.noCallYet": "No LLM call yet this session — click to check",
  "rateLimitWidget.probing": "LLM …",
  "rateLimitWidget.error": "LLM !",
  "rateLimitWidget.idle": "LLM —",
  "rateLimitWidget.mockMode": "Mock mode — quota display unavailable",
  "rateLimitWidget.mock": "LLM mock",
  "rateLimitWidget.rateLimited": "Rate limited · {retryIn}s",
  "rateLimitWidget.usage": "LLM {tokensRem}/{tokensLim} · ↻{reset}s",
  "rateLimitWidget.unknown": "LLM —/—",
  "rateLimitWidget.refreshQuota": "Refresh quota",
  "rateLimitWidget.tokensPerMin": "Tokens/min: {remaining} of {limit}",
  "rateLimitWidget.resetsInSeconds": " (resets in {seconds}s)",
  "rateLimitWidget.requestsPerDay": "Requests/day: {remaining} of {limit}",
  "rateLimitWidget.resetsInMinutes": " (resets in {minutes}m)",
  "rateLimitWidget.tokensToday": "~{used} of {limit} tokens today",
  "rateLimitWidget.requestsToday": "~{used} of {limit} requests today",
  "rateLimitWidget.model": "Model: {model}",
  "rateLimitWidget.asOfAgo": "As of {seconds}s ago",
  "rateLimitWidget.orgWide": "Limits are org-wide and per-model",
  "rateLimitWidget.drainsIn": " (drains in {duration})",
  "rateLimitWidget.resetsIn": " (resets in {duration})",
  "rateLimitWidget.minutes": "{n}m",
  "rateLimitWidget.hours": "{n}h",
  "rateLimitWidget.days": "{n}d",
  "rateLimitWidget.spend24h":
    "Last 24h spend: {prompt} prompt, {completion} completion, {reasoning} reasoning tokens",
  "rateLimitWidget.azureMonth": "Azure TTS: {used} of {limit} characters this month",

  // UiPreviewBanner.svelte
  "uiPreview.banner": "Preview: every {language} label",

  // LanguageSelector.svelte
  "languageSelector.activeLanguage": "Active language",

  // PlannerChat.svelte
  "plannerChat.emptyHint":
    "Describe what you want to learn — a trip, a theme, a situation — and the planner will propose your next days.",
  "plannerChat.placeholder": "Message the planner…",
  "plannerChat.daysPerBatch": "Days per batch",
  "plannerChat.quickPlanButton": "Plan the next {batchSize} days",
  "plannerChat.quickPlanMessage": "Plan the next {batchSize} days.",
  "plannerChat.thinking": "Thinking…",
  "plannerChat.send": "Send",

  // LessonReader.svelte
  "lessonReader.transcriptFailed": "Couldn't load the word marks.",
  "lessonPager.failed": "Couldn't load the next lesson.",
  "lessonPager.sessionsFailed": "Couldn't load the next session.",

  // masteryBands.ts
  // One label for both the "none" (no card) and "new" (never studied) bands —
  // see masteryBands.ts::bandLabel for why they are not named apart.
  "masteryBands.bandNew": "New",
  "masteryBands.bandLearning": "Learning",
  "masteryBands.bandDays": "Days",
  "masteryBands.bandWeeks": "Weeks",
  "masteryBands.bandMonths": "Months",
  "masteryBands.bandSolid": "Half a year +",
  "masteryBands.bandSuspended": "Suspended",
  "masteryBands.noCardYet": "No card yet",
  "masteryBands.markedKnown": "marked known",
  "masteryBands.holdsLessThanDay": "holds < 1 day",
  "masteryBands.holdsDays": { one: "holds ~1 day", other: "holds ~{count} days" },
  "masteryBands.holdsWeeks": { one: "holds ~1 week", other: "holds ~{count} weeks" },
  "masteryBands.holdsMonths": { other: "holds ~{count} months" },
  "masteryBands.holdsYears": { one: "holds ~1 year", other: "holds ~{count} years" },
  "masteryBands.understand": "Understand: {label}",
  "masteryBands.produce": "Produce: {label}",

  // readingActions.svelte.ts
  "readingActions.confirmResetWord":
    "Reset this word? It will be forgotten in Anki too and re-learned from scratch.",

  // cards/+page.svelte
  "cards.synced": "Synced with AnkiWeb",
  "cards.pageTitle": "Cards",
  "cards.statTotal": "total",
  "cards.statNew": "new",
  "cards.statLearning": "learning",
  "cards.statReview": "review",
  "cards.searchPlaceholder": "Search cards",
  "cards.allStates": "All states",
  "cards.stateNew": "new",
  "cards.stateLearning": "learning",
  "cards.stateReview": "review",
  "cards.stateRelearning": "relearning",
  "cards.stateSuspended": "suspended",
  "cards.stateKnown": "known",
  "cards.deleteSelected": "Delete selected ({count})",
  "cards.refresh": "Refresh",
  "cards.colText": "text",
  "cards.colTranslation": "translation",
  "cards.colState": "state",
  "cards.colDue": "due",
  "cards.colReps": "reps",
  "cards.colActions": "actions",
  "cards.noItemsFound": "No items found.",
  "cards.failed": "Couldn't load your cards.",
  "cards.save": "Save",
  "cards.cancel": "Cancel",
  "cards.changeImageTitle": "Change image",
  "cards.addImage": "Add image",
  "cards.actionsFor": "Actions for {text}",
  "cards.changeImage": "Change image…",
  "cards.clozeSentence": "Cloze sentence…",
  "cards.edit": "Edit",
  "cards.reset": "Reset",
  "cards.unsuspend": "Unsuspend",
  "cards.suspend": "Suspend",
  "cards.delete": "Delete",
  "cards.prev": "prev",
  "cards.pageLabel": "page",
  "cards.next": "next",
  "cards.confirmDeleteItem": "Delete this item?",
  "cards.confirmResetItem":
    "Reset this item? It will be forgotten in Anki too and re-learned from scratch.",
  "cards.confirmBulkDelete": "Delete {count} selected items?",

  // settings/+page.svelte
  "settings.heading": "Settings",
  "settings.appearance": "Appearance",
  "settings.appearanceDesc": "Choose a theme, or follow your device's setting.",
  "settings.themeAriaLabel": "Theme",
  "settings.themeSystem": "System",
  "settings.themeLight": "Light",
  "settings.themeDark": "Dark",
  "settings.downloads": "Downloads",
  "settings.downloadsDesc": "Cache lessons on wifi so they replay offline for free.",
  "settings.autoDownload": "Auto-download on wifi: ",
  "settings.on": "On",
  "settings.off": "Off",
  "settings.account": "Account",
  "settings.signedInAs": "Signed in as {email}.",
  "settings.signOut": "Sign out",
  "settings.mediaTraceHeading": "Media button log",
  "settings.mediaTraceCount": {
    one: "{count} entry recorded.",
    other: "{count} entries recorded.",
  },
  "settings.mediaTraceCopy": "Copy",
  "settings.mediaTraceClear": "Clear",
  "settings.mediaTraceTurnOff": "Turn off",
  "settings.mediaTraceTurnOn": "Turn on",
  "settings.mediaTraceDesc":
    "Records what the car, a headset or Google tells the player, and where each step lands, so a drive can be checked afterwards.",
  "settings.mediaTraceSourceAsk": "What is sending them?",
  "settings.mediaTraceSourceCar": "Car buttons",
  "settings.mediaTraceSourceVoice": "Google voice",
  "settings.mediaTraceSourceHeadset": "Headset",
  "settings.mediaTraceSourcePhone": "Phone",
  "settings.mediaTraceSend": "Send to TunaTale",
  "settings.mediaTraceSent": { one: "Sent {count} entry.", other: "Sent {count} entries." },
  "settings.mediaTraceSendFailed": "Couldn't send: {error}",

  // routes/+page.svelte
  "home.taglineNamed": "AI-powered {name}, tuned to what you know.",
  "home.taglineGeneric": "AI-powered language learning, tuned to what you know.",
  "home.pageTitle": "Lessons",
  "home.cancel": "Cancel",
  "home.newCurriculum": "+ New curriculum",
  "home.planHeading": "Plan a curriculum",
  "home.topicLabel": "Topic",
  "home.topicPlaceholder": "e.g. ordering coffee at a café",
  "home.cefrLabel": "CEFR Level",
  "home.starting": "Starting…",
  "home.startPlanning": "Start planning",
  "home.noCurricula": "No curricula yet.",
  "home.noCurriculaHint": "Use “+ New curriculum” above to generate your first one.",
  "home.daysListened": "{listened} of {total} days listened",
  "home.listensFailed": "Couldn't load your listening progress.",
  "home.allListened": "All {count} days listened ✓",
  "home.upNext": "Up next",
  "home.listened": "Listened ✓",
  "home.dayN": "Day {position}",
  "home.allLessons": "All lessons",
  "home.otherCurricula": "Other curricula",
  "home.reviewSessions": "Review sessions",
  "home.working": "Working…",
  "home.newReviewSession": "+ New review session",
  "home.writeByHand": "Write one by hand instead",
  "home.copyPromptFirst":
    "No review words are saved in this browser for this language. Copy the prompt again, then import your story.",
  "home.rsBlurb":
    "Built from the words you are closest to forgetting, across everything you have learned — not from any one curriculum.",
  "home.curriculaFailed": "Couldn't load your curricula.",
  "home.lessonsFailed": "Couldn't load your lessons.",
  "home.titlesFailed": "Couldn't load the lesson titles.",
  "home.sessionsFailed": "Couldn't load your review sessions.",
  "home.noReviewSessions": "No review sessions yet.",
  "home.reusedOf": "reused {used} of {total}",
  "home.wordsForgetting": "words you were forgetting",
  "home.nothingDue": "Nothing to review right now — no vocabulary is due in this language today.",
  "home.allReviewSessions": "All review sessions",

  // review/+page.svelte
  "review.pageTitle": "Review",
  "review.fsrsDefaults": " · FSRS: defaults",
  "review.failed": "Couldn't load your reviews.",
  "review.doneForToday": "Done for today",
  "review.reviewedCount": "Reviewed: {count}",
  "review.home": "Home",
  "review.recognition": "Recognition",
  "review.production": "Production",
  "review.openInCardsTitle": "Open this card in the Cards viewer (new tab)",
  "review.cardDetails": "Card details ↗",

  // routes/+layout.svelte
  "loadError.retry": "Retry",
  "layout.countsFailed": "Couldn't load your review counts.",
  "layout.navReview": "Review",
  "layout.navLessons": "Lessons",
  "layout.navCards": "Cards",
  "layout.navReference": "Reference",
  "layout.navSettings": "Settings",

  // login/+page.svelte
  "login.pageTitle": "Sign in",
  "login.lede": "Sign in to continue.",
  "login.emailLabel": "Email",
  "login.passwordLabel": "Password",
  "login.signingIn": "Signing in…",
  "login.signIn": "Sign in",
  "login.tryAgainInMinutes": ". Try again in about {count} minutes",
  "login.tryAgainInSeconds": ". Try again in {count} seconds",

  // invite/+page.svelte
  "invite.pageTitle": "Accept invite",
  "invite.lede": "Choose an email and password to set up your account.",
  "invite.tokenLabel": "Invite token",
  "invite.emailLabel": "Email",
  "invite.passwordLabel": "Password",
  "invite.redeeming": "Creating account…",
  "invite.redeem": "Create account",

  // c/[curriculumId]/l/[lessonId]/+page.svelte
  "lessonPage.synced": "Synced with AnkiWeb",
  "lessonPage.confirmRegenerate":
    "Regenerate Day {position}? This creates a new version of the dialogue using the current generation prompt. Your existing cards are kept; new vocabulary and morphology drills are added on the next listen + sync.",
  "lessonPage.regenerationFailed": "Regeneration failed",
  "lessonPage.regenerating": "Regenerating…",
  "lessonPage.regenerateDay": "Regenerate Day {position}",
  "lessonPage.regenHelp":
    "Regenerating rewrites this day's dialogue with the current prompt (better declension & conjugation coverage). Existing cards stay; new vocabulary and morphology drills are added when you next listen and sync.",
  "lessonPage.lastRegenFailed": "Last regeneration failed: ",
  "lessonPage.confirmDelete": "Confirm delete",
  "lessonPage.deleteDay": "Delete day {position}",
  "lessonPage.lessonNavAria": "Lesson navigation",
  "lessonPager.day": "Day {position}",
  "lessonPage.rendering": "Rendering…",
  "lessonPage.renderAudio": "Render Audio",
  "rerender.title": "Re-render audio",
  "rerender.pickOne": "Pick at least one section.",
  "rerender.pricing": "Pricing…",
  "rerender.free": "Nothing new to synthesize: every clip is already cached.",
  "rerender.estimate": "About {chars} characters ({share} of the monthly allowance).",
  "rerender.gemini": "Plus about ${usd} for Gemini voices.",
  "rerender.buttonWhole": "Re-render all sections",
  "rerender.buttonSome": {
    one: "Re-render {count} section",
    other: "Re-render {count} sections",
  },
  "rerender.rendering": "Rendering…",
  "rerender.done": "Re-rendered.",
  "rerender.failed": "Re-render failed: {message}",
  "lessonPage.lessonTools": "Lesson tools",
  "lessonPage.reusedCoverage": "Reused {used} of {total} words you were forgetting",
  "lessonPage.regenHelpAria": "What does regenerate do?",
  // Zero-gloss repair, mirroring the review-sessions page (tunatale-ngx3). The
  // reviewSessions.* strings are entity-neutral, so identical wording is right.
  "lessonPage.glossNotice": "No hover translations — the gloss pass came back empty.",
  "lessonPage.restoreGlosses": "Restore glosses",
  "lessonPage.restoring": "Restoring…",
  "lessonPage.keepsDialogue": "Keeps the dialogue — only the hover translations are rebuilt.",

  // review-sessions/[sessionId]/ReviewSessionReader.svelte
  "reviewSessions.january": "January",
  "reviewSessions.february": "February",
  "reviewSessions.march": "March",
  "reviewSessions.april": "April",
  "reviewSessions.may": "May",
  "reviewSessions.june": "June",
  "reviewSessions.july": "July",
  "reviewSessions.august": "August",
  "reviewSessions.september": "September",
  "reviewSessions.october": "October",
  "reviewSessions.november": "November",
  "reviewSessions.december": "December",
  "reviewSessions.backToSessions": "Review sessions",
  "reviewSessions.sessionNavAria": "Session navigation",

  // review-sessions/+page.svelte
  "reviewSessionsIndex.title": "Review sessions",
  "reviewSessions.reusedOf": "reused {used} of {total}",
  "reviewSessions.reusedFraction": "{used}/{total} reused",
  "reviewSessions.coverageTooltip": "{coverage} words you were forgetting",
  "reviewSessions.confirmRewrite":
    "Rewrite this session's dialogue? It keeps its date and its place in the list, and is rebuilt from what has decayed NOW — so the words it drills may differ from the ones it used before. Existing cards are kept. Any audio already rendered for it is discarded.",
  "reviewSessions.glossNotice": "No hover translations — the gloss pass came back empty.",
  "reviewSessions.preparing": "Preparing…",
  "reviewSessions.prepareAudio": "Prepare audio",
  "reviewSessions.sessionTools": "Session tools",
  "reviewSessions.sessionExplainer":
    "A review session — built from what has decayed across your whole deck, with no theme and no place in any curriculum.",
  "reviewSessions.restoring": "Restoring…",
  "reviewSessions.restoreGlosses": "Restore glosses",
  "reviewSessions.keepsDialogue": "Keeps the dialogue — only the hover translations are rebuilt.",
  "reviewSessions.rewriting": "Rewriting…",
  "reviewSessions.rewriteDialogue": "Rewrite dialogue",
  "reviewSessions.rewriteHelpAria": "What does rewriting do?",
  "reviewSessions.rewriteHelpLead":
    "Rewrites this session's dialogue with the current prompt, keeping its date and its place in the list. It is rebuilt from what has decayed ",
  "reviewSessions.rewriteHelpEmphasis": "now",
  "reviewSessions.rewriteHelpTail":
    ", so the words it drills may differ from last time. Existing cards stay; any audio already rendered is discarded and can be prepared again.",

  // review-sessions/[sessionId]/ReviewSessionReader.svelte delete (tunatale-ncdm)
  "reviewSessionPage.deleteSession": "Delete session",
  "reviewSessionPage.confirmDelete": "Confirm delete",

  // c/[curriculumId]/plan/+page.svelte
  "plan.pageTitle": "Plan",
  "plan.daysCommittedSoFar": "{count} days committed so far.",
  "plan.pressureNatural": "Theme first",
  "plan.pressureBalanced": "Balanced",
  "plan.pressureInsistent": "Review first",
  "plan.hintNatural":
    "Lessons stay on their theme. Words you are forgetting appear only where they fit.",
  "plan.hintBalanced": "Lessons look for openings to work in words you are forgetting.",
  "plan.hintInsistent": "Lessons bend their theme to fit in more of the words you are forgetting.",
  "plan.committedDays": { one: "{count} day committed", other: "{count} days committed" },
  "plan.reviewWords": "Review words",
  "plan.auto": "Auto",
  "plan.manual": "Manual",
  "plan.messagePlaceholder": "Message the planner…",
  "plan.daysPerBatch": "Days per batch",
  "plan.copyPrompt": "Copy prompt",
  "plan.pastePlaceholder": "Paste Claude's reply…",
  "plan.editMessage": "Edit message",
  "plan.submitting": "Submitting…",
  "plan.submitReply": "Submit reply",
  "plan.confirmReset": "Confirm reset",
  "plan.resetChat": "Reset chat",

  // c/[curriculumId]/+page.svelte
  "curriculum.pageTitle": "Course",
  "curriculum.backToLessons": "Lessons",
  "curriculum.dayCount": { one: "{count} day", other: "{count} days" },
  "curriculum.planLink": "Plan next days",
  "curriculum.outlineFailed": "Couldn't load what each lesson holds.",
  "curriculum.dueFailed": "Couldn't load the card counts.",
  "curriculum.progressFailed": "Couldn't load your listening progress, so Next up is hidden.",
  "curriculum.blockProgress": "{done} of {total}",
  "curriculum.nextUp": "Next up",
  "curriculum.nextUpIn": "Next up · {lesson}",
  "curriculum.showOutline": "What's in {title}",
  "curriculum.part.key_phrases": "Key phrases",
  "curriculum.part.dialogue": "Dialogue",
  "curriculum.part.drill": "Drill",
  "curriculum.part.take_role": "Take a Role",
  "curriculum.drillCount": { one: "{count} drill", other: "{count} drills" },
  "curriculum.drillLine": "Drill {n} · {model}",
  "curriculum.drillKind.question_answer": "Questions and answers",
  "curriculum.stepCount": { one: "{count} step", other: "{count} steps" },
  "curriculum.dueBadge": { one: "{count} card due", other: "{count} cards due" },
  "curriculum.delete": "Delete",
  "curriculum.confirmDelete": "Confirm delete",
  "curriculum.deleteTopic": "Delete {topic}",
  "curriculum.confirmDeleteTopic": "Confirm delete {topic}",

  // DrillForms.svelte
  "drillForms.heading": "In this drill",
  "drillForms.new": "New",
  "drillForms.newTitle": "You are asked for these forms without hearing them first",
  "drillForms.reveal": "Show the form for: {english}",
  "drillForms.progressHeading": "Before the next pattern",
  "drillForms.drillDays": "Days you heard the drill",
  "drillForms.firstPasses": "Cards past a first review",
  "drillForms.passRate": "Reviews passed",
  "drillForms.noReviews": "none yet",
  "drillForms.stuck": "Stuck",
  "drillForms.passed": "Passed",

  // reference/ — the Reference tab and the verb chart (tunatale-h0q3.47)
  "reference.title": "Reference",
  "reference.none": "No reference pages for this language yet.",
  "reference.failed": "Couldn't load the reference pages.",
  "reference.chartFailed": "Couldn't load the verb chart.",
  "reference.noChart": "No verb chart for this language.",
  "reference.howToRead": "How to read the chart",
  "reference.jumpTo": "Jump to a trigger",
  "reference.showLiterary": "Show literary and archaic forms",
  "reference.verbType": "Verb type",
  "reference.trigger": "Trigger",
  "reference.aspect": "Aspect",
  "reference.sameAsAbove": "same as the perfective",
  "reference.noForm": "no form",

  // GradePage.svelte (tunatale-5i1p.3)
  "gradePage.title": "Grade",
  "gradePage.back": "Back",
  "gradePage.tabUnderstand": "Understand · {count}",
  "gradePage.tabSay": "Say it · {count}",
  "gradePage.tabNew": "New cards · {count}",
  "gradePage.rangeLabel": "Due range",
  "gradePage.due": "Due",
  "gradePage.rangeNow": "now",
  "gradePage.rangeDays": "{count} days",
  "gradePage.rangeAll": "all",
  "gradePage.rangeValue": "{count} d",
  "gradePage.rangeLess": "One day less",
  "gradePage.rangeMore": "One day more",
  "gradePage.empty": "Nothing due in this range.",
  "gradePage.later": "{count} more due later. Widen the range to see them.",
  "gradePage.held": {
    one: "{count} more waits for another day: a row above shows its answer.",
    other: "{count} more wait for another day: a row above shows each one's answer.",
  },
  "gradePage.showHidden": "Show the hidden word",
  "gradePage.showEnglish": "Show the English",
  "gradePage.showMeaning": "Show the meaning",
  "gradePage.step": "step {step} of {of}",
  "gradePage.newWords": "Words",
  "gradePage.newContrast": "Contrast cards",
  "gradePage.newDrills": "Drill cards",
  "gradePage.newNone": "Nothing new to add from this lesson.",
  "gradePage.add": "Add ✓",
  "gradePage.off": "Off",
  "gradePage.notToday": "Not today",
  // A waiting drill card: the sync brings it (tunatale-h0q3.117).
  "gradePage.drillLater": "Later",
  // What a drill card asks, when its lesson has no line of its own (tunatale-h0q3.116).
  "gradePage.taskSubstitution": "Say it with the new word.",
  "gradePage.taskTransformation": "Change the sentence.",
  "gradePage.taskTrueFalse": "True or false?",
  "gradePage.taskChoice": "Fill the gap.",
  "gradePage.taskQuestion": "Answer the question.",
  "gradePage.steps": { one: "{count} step", other: "{count} steps" },
  "gradePage.showWaiting": {
    one: "Show the {count} that waits",
    other: "Show the {count} that wait",
  },
  // The first line of a page with nothing to grade.
  "gradePage.nothingNewCards": "Nothing to grade yet. This lesson's new cards:",
  "gradePage.nothingAddMore": "Nothing to grade yet. Cards you can still add:",
  "gradePage.nothingWaiting": {
    one: "Nothing to grade yet. {count} card from this lesson starts in Review.",
    other: "Nothing to grade yet. {count} cards from this lesson start in Review.",
  },
  "gradePage.nothingAtAll": "Nothing to grade on this lesson.",
  // Why some cards wait: the day's new-card budget, and what used it.
  "gradePage.budgetUsedUp": {
    one: "Today's {count} new card is used up.",
    other: "Today's {count} new cards are used up.",
  },
  "gradePage.budgetSplit": "{fit}, {wait}.",
  "gradePage.budgetFit": { one: "{count} fits today", other: "{count} fit today" },
  "gradePage.budgetWait": { one: "{count} waits", other: "{count} wait" },
  "gradePage.budgetMore": "Save this lesson again another day to add more. Tap one to add it now.",
  "gradePage.restCome": "The rest come on their own, a few a day. Tap one to add it now.",
  "gradePage.theseCome": "These come on their own, a few a day. Tap one to add it now.",
  "gradePage.drillsCome":
    "The drill cards come on their own, a few a day. The words wait for your next Save here.",
  "gradePage.usedByLesson": "{count} from {title}",
  "gradePage.usedByLabels": {
    one: "{count} word for the app's labels",
    other: "{count} words for the app's labels",
  },
  "gradePage.usedByReview": "{count} started in Review",
  "gradePage.usedByOther": "{count} other",
  "gradePage.waitingNew": {
    one: "{count} card from this lesson is still new; card reviews introduce it.",
    other: "{count} cards from this lesson are still new; card reviews introduce them.",
  },
  "gradePage.studiedAgain": {
    one: "Studied {count} time, last on {date}. Saving counts as studying it again today.",
    other: "Studied {count} times, last on {date}. Saving counts as studying it again today.",
  },
  "gradePage.studiedToday": {
    one: "Studied {count} time, last on {date}. Today's study is already counted; saving again adds none.",
    other:
      "Studied {count} times, last on {date}. Today's study is already counted; saving again adds none.",
  },
  "gradePage.grades": { one: "{count} grade", other: "{count} grades" },
  "gradePage.newCards": { one: "{count} new card", other: "{count} new cards" },
  "gradePage.save": "Save · {grades} · {cards}",
  "gradePage.saveCards": "Save · {cards}",
  "gradePage.markStudied": "Mark as studied",
  "gradePage.saving": "Saving…",
  "gradePage.failed": "Couldn't load your cards.",
  "gradePage.saveUnknown": "Save",
  "gradePage.saved": "Saved",
  "gradePage.savedGraded": "{count} graded",
  "gradePage.savedStudied": "counted as studied",
  "gradePage.savedTurnedOff": "{count} turned off",
  "gradePage.firstSaveStudies": "Saving marks this lesson studied.",
  "gradePage.stale":
    "Some cards changed since this page loaded. The list is refreshed; check it and save again.",
  "gradePage.open": "Grade",
  "gradePage.newSentences": "Sentences",
  "gradePage.sentencesCount": {
    one: "{count} line · {cards}",
    other: "{count} lines · {cards}",
  },
  "gradePage.sentencesHint": "Tap a word to make it a blank. Tap a blank to drop it.",
  "gradePage.showLines": {
    one: "Show the lesson's {count} line ›",
    other: "Show the lesson's {count} lines ›",
  },
  "gradePage.showMoreLines": {
    one: "Show {count} more line ›",
    other: "Show {count} more lines ›",
  },
  "gradePage.sentenceRefused":
    "A sentence change was not saved, and nothing else was either: {reason}",
  "gradePage.notMade": "Not made, no meaning found: {words}. Everything else was saved.",

  // SentenceLineEditor.svelte (tunatale-h0q3.67)
  "sentenceLine.cards": { one: "{count} card", other: "{count} cards" },
  // A part of its scene line (tunatale-tegj.28), beside the speaker on the Grade page.
  "sentenceLine.part": "part {part} of {parts}",
  "sentenceLine.whole": "whole sentence",
  "sentenceLine.wholeOn": "whole sentence ✓",
  "sentenceLine.wholeCard": "The whole-sentence card",
  "sentenceLine.glossAtSave": "meaning written when you save",
  "sentenceLine.keepsOne":
    "This line's note is in Anki, so it keeps at least one card. Turn another one on first.",
  "sentenceLine.reviewed":
    "{card} has been reviewed. Turning it off deletes its history at the next sync.",
  "sentenceLine.keep": "Keep it",
  "sentenceLine.turnOff": "Turn it off",

  // ReadClozeBar.svelte (tunatale-h0q3.69): Read's Cloze… under a transcript line
  "readCloze.save": "Save",
  "readCloze.saving": "Saving…",
  "readCloze.cancel": "Cancel",
  "readCloze.saved": { one: "Saved: {count} new card", other: "Saved: {count} new cards" },
  "readCloze.savedNoNew": "Saved",
  "readCloze.refused": "Not saved: {reason}",

  // +error.svelte
  "error.genericFallback": "Something went wrong",
  "error.backToTunaTale": "Back to TunaTale",

  // WordSpan.svelte
  "wordSpan.undo": "Undo ↩",
  "wordSpan.startLearning": "Start learning",
  "wordSpan.adding": "Adding…",
  "wordSpan.addFailed": "Not added. Try again.",

  // AudioDownloads.svelte
  "audioDownloads.downloadAll": "Download All Sections",

  // LlmActivityLog.svelte and stores/llmActivity.svelte.ts
  "llmActivity.pipelineLine": "[pipeline] day {day}: {state} — {message}",
  "llmActivity.callLine": "[llm] {provider}/{model} {status} {latency}ms",

  // LlmHealthBanner.svelte
  "llmHealthBanner.failing":
    "LLM provider failing{fallback}. Check GROQ_API_KEY in backend/.env and restart the backend.",
  "llmHealthBanner.failingWithError":
    "LLM provider failing — {message} ({ago}){fallback}. Check GROQ_API_KEY in backend/.env and restart the backend.",
  "llmHealthBanner.fallbackSuffix": " — using local fallback",
  "llmHealthBanner.agoSeconds": "{count}s ago",
  "llmHealthBanner.agoMinutes": "{count}m ago",
  "llmHealthBanner.checkNow": "Check now",
  "llmHealthBanner.checking": "Checking…",

  // MasteryLine.svelte
  "masteryLine.understand": "Understand",
  "masteryLine.produce": "Produce",
  "masteryLine.segment.new": { one: "{count} new", other: "{count} new" },
  "masteryLine.segment.learning": { one: "{count} learning", other: "{count} learning" },
  "masteryLine.segment.due": { one: "{count} due", other: "{count} due" },
  "masteryLine.segment.review": { one: "{count} review", other: "{count} review" },
  "masteryLine.segment.known": { one: "{count} known", other: "{count} known" },

  // QueueStatsWidget.svelte
  "queueStats.summary": "{new} new · {learning} learning · {review} review",

  // VerbChart.svelte
  "verbChart.sourceP": "Wp",

  // ImageEditModal.svelte
  "imageEditModal.urlPlaceholder": "https://example.com/image.jpg",

  // grading/grade.ts: dueLabel
  "grade.dueLate": { one: "{count}d late", other: "{count}d late" },
  "grade.dueToday": "today",
  "grade.dueIn": { one: "in {count}d", other: "in {count}d" },

  // planner.ts
  "planner.committedDay": "Committed day {start}.",
  "planner.committedDays": "Committed days {start}-{end}.",

  // routes/c/[curriculumId]/+page.ts
  "curriculum.notFound": "Curriculum not found",

  // routes/c/[curriculumId]/l/[lessonId]/+page.ts
  "lesson.pageTitle": "Lesson",
  "lesson.notFound": "Lesson not found",
} satisfies Record<string, Message>;
