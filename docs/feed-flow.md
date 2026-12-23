# The feed flow: counter node, scale and app

How a feed gets from a jar on the scale to a row in the notebook. The prose
is in the code that does it: `app/services/station.py` (every judgement of
the feed), `app/services/jar_ident.py` (which tag is on the reader),
`app/services/scale_live.py` (the live weight), `firmware/counter-node/src/`
(`nfc.cpp` the reader, `main.cpp` the scale's Bluetooth link). This page is
the contract between them. The table at the end is the whole of it: **code
that does something the table does not say is wrong, and so is a table row
no test walks.** `tests/test_feed_flow.py` has one test per row, named by
the row's number (C15 and table T are in `tests/test_tag_reader_down.py`); the node's rows are in
`firmware/counter-node/test/test_native/test_reader_watch.h`.

## Who knows what

- **The node** reads the scale over Bluetooth and the tag reader over I2C,
  and says what it sees as lines. It decides nothing about a feed.
- **The app** holds at most one feed (`station.Session`) and, with no feed,
  at most one *armed* jar tag. Pages draw what the app says and send button
  presses; they decide nothing either.

## Words used in the table

| Word | Exactly |
| --- | --- |
| at rest | the scale's stable flag is set, or the reading has not changed for 1.0 s (`Reading.settled`) |
| steady | at rest, and within 1.5 g of one figure for 2.0 s without a break (`HOLD_S`, `STEADY_G`) |
| on the scale | at rest and reading at least 20 g (`MIN_JAR_G`) |
| empty scale | at rest and within 2 g of zero (`TOLERANCE_G`) |
| contents | the reading less the jar's recorded empty weight |
| empty jar | contents from -40 g to +8 g (`LID_G` under, `EMPTY_BAND_G` over) |
| looks like an empty jar | within 40 g (`LID_G`) of any empty weight the notebook knows: this jar's, its type's, any other jar's. 40 g is a lid. |
| double tap | two presses of the scale with a hand: each at least 25 g over what rested there and back within 2.0 s, the second landing within 2.0 s of the first ending. It counts as the second lands. (`_knocked`) |
| the card's button | the one button the card offers. A double tap presses it wherever the table says "double tap". |
| tag read | the reader found the same tag on two polls running; the node says `tag` once, then again every 5 s while it stays |
| tag lost | a tag that was read has not been found for 1.5 s; the node says `tag_gone` |
| armed | a jar's tag was read with no feed under way and has not started a feed yet. It stays armed while the tag is on the reader and for 20 s after it is lost (`TAG_START_S`). One arming starts at most one feed. |
| link up | the node connected to the scale and finished its handshake (`status ready`); readings follow |
| link down | the scale disconnected, or sent nothing for 3 s; no readings |

## State transition table

### A. The node's tag reader (`nfc.cpp`, `pn532::ReaderWatch`)

| # | State | Event | Exact criteria | Next state | What is said or done |
| --- | --- | --- | --- | --- | --- |
| A1 | SETUP | reader answers | GetFirmwareVersion, SAMConfiguration and the retry setting each answered with *its own* reply code | POLLING | `nfc ready` |
| A2 | SETUP | reader does not answer | 5 failures in a row (no ACK in 100 ms, no reply in 400 ms, a damaged reply, a reply to another command) | LOST | `nfc absent`, with the bus error and both line levels |
| A3 | POLLING | poll finds a tag | the same UID on 2 rounds running (a round: field off 10 ms, on 10 ms, one poll; a second poll after halting the first tag) | POLLING, tag present | `tag <uid>` |
| A4 | POLLING, tag present | poll finds nothing | that UID not found for 1.5 s | POLLING | `tag_gone <uid>` |
| A5 | POLLING, no tag | time passes | never: nothing happens on a timer (0.6.4 set the reader up again every 60 s, and it froze holding SCL low 3 to 60 minutes after each power-up; 0.6.5 does not) | POLLING | nothing |
| A6 | POLLING, no tag | something is put on the scale | the scale reads 100 g or more at rest, having read under 20 g since the last time, and no tag is present 1.5 s later | SETUP | nothing said; counted as a `nudge`. If a tag is then read within 5 s the node counts a `cure` and the app logs a warning: the reader had stopped hearing |
| A7 | POLLING | reader stops answering | 5 failures in a row, as A2 | LOST | every present tag `tag_gone`, then `nfc absent` |
| A8 | POLLING | rounds stop | no round finished for 30 s | SETUP | counted as `stalled` |
| A9 | LOST | 10 s pass | always | SETUP | the I2C controller is started over first |
| A10 | LOST | still lost | the reader answered earlier this boot and 3 tries in a row have failed; no update or sticker under way | LOST | `nfc restarting`, then the node restarts, once a boot |
| A11 | POLLING or SETUP | reader lost (A2, A7) | every time, on a board with a switch on the reader's supply (`PIN_PN532_POWER`; the C6: GPIO 19, Grove port D8, high is on) | LOST, supply off | the supply is cut for 2.0 s and the reader is not spoken to until 0.5 s after it is back (`pn532::PowerCut`); counted as `cuts`. With no switch fitted the pin moves and nothing else does |
| A12 | LOST | a minute passes | always, over Wi-Fi | LOST | `nfc absent` again, with how the bus stands now: the last send's error, both lines, whether the reader's address answers (`probe`: 0 yes) and how many of the tap tag's two addresses do (`tap`). `tap` 2 with `probe` not 0 is a dead reader on a live bus; `tap` 0 is the bus or the cable |

Never in any state: the reader is not put to sleep on a timer (0.6.2 and
0.6.3 did; the reader stopped answering 13 minutes after the first one),
nor set up again on one (0.6.4 did, every minute; see A5). A reader that
froze holding SCL low (`bus err 4 sda 1 scl 0`) is not cured by A9 or A10:
the node's restart leaves its power on. Only cutting the power clears it.
Nor is a reader that simply stops acknowledging its address with both lines
free (`bus err 4 sda 1 scl 1`, 2026-12-22: lost at 21:45, answered for three
rounds after the first restart, then never again through 6,000 tries in
eighteen hours). A11 is that cut, done by the node, and needs the switch;
without one a person unplugs the node, and every page that waits for a tag
says so (C15, T1, T2).

### B. The node's link to the scale (`main.cpp`)

| # | State | Event | Exact criteria | Next state | What is said or done |
| --- | --- | --- | --- | --- | --- |
| B1 | SCANNING | scale seen | an advertisement with the scale's name and model | CONNECTING | `status connecting` |
| B2 | CONNECTING | handshake done | connected and the handshake answered within 8 s | READY | `status ready`; the app counts a new link |
| B3 | CONNECTING | no handshake | not answered in 8 s, or the connection failed | SCANNING | `status scanning` |
| B4 | READY | reading | each frame from the scale | READY | `live` about 5.5 times a second; `weight` when a new weight has come to rest |
| B5 | READY | tare | the scale says it was zeroed (its button, or the app's command) | READY | `tare` |
| B6 | READY | link down | disconnected, or no frame for 3 s | SCANNING | `status scanning` or `scale_off` |

### C. The app with no feed under way (`station.start_by_tag`, `station.waiting`)

| # | State | Event | Exact criteria | Next state | What the baker sees |
| --- | --- | --- | --- | --- | --- |
| C1 | IDLE | tag read | a jar's tag | ARMED | open pages go to that jar; "Rye DIY: put it on the scale." |
| C2 | IDLE | tag read | an ingredient's tag, or one that marks nothing | IDLE | nothing starts (Supplies and the tag page show it) |
| C3 | ARMED | weight comes to rest | on the scale; the jar is one that is fed and has an empty weight; contents more than +8 g | feed: ASK (D1) | "This jar or a clean one?", said aloud |
| C4 | ARMED | weight comes to rest | as C3, and an empty jar | feed: STARTER (D8) | the opening card: a clean jar, its weight |
| C5 | ARMED | weight comes to rest | on the scale, contents under -40 g | ARMED | "That is lighter than Rye DIY's jar. Is it the right jar?" |
| C6 | ARMED | scale reads nothing with the tag on the reader | link up, empty scale for 3 s, the tag still present | ARMED | "The scale reads zero. If the jar is on it, the scale was switched on under it: lift the jar off and put it back." |
| C7 | ARMED | link down | no readings (scale asleep or off) | ARMED | "Press the scale's button to wake it." |
| C8 | ARMED | the jar cannot be started by its tag | never weighed empty, archived, or not a jar that is fed | ARMED | says which, once; the picker still works by hand |
| C9 | ARMED | tag lost | 20 s since it was lost and nothing started | IDLE | the line goes |
| C10 | ARMED | scale was zeroed under the jar, jar since lifted | at rest at -20 g or lower | ARMED | the app zeroes the scale (at most once in 3 s); with C6 this is the lift: the jar put back now reads true and C3 or C4 follows. Never with no jar armed: a bowl tared for a bake is the baker's own |
| C11 | ARMED | another jar's tag read | a different jar's tag | ARMED for the new jar | as C1 |
| C12 | ARMED | a feed is started by hand | the picker | feed | the arming is spent |
| C13 | IDLE or ARMED | double tap | any | same | nothing: a double tap only ever answers a card |
| C14 | IDLE | weight at rest, no tag | 100 g or more at rest for 4 s, no jar armed, once per putting-down | ASK, or IDLE | exactly one fed jar weighs this (within 10 g of its empty weight plus its last feed on the scale, no other jar within 25 g): its feed starts at ASK, written `identified_by: weight`. Otherwise: "No tag was read for what is on the scale. Pick the jar." until it is lifted off. A cancelled feed does not come back until the jar has been lifted |
| C15 | IDLE | weight at rest, no tag, reader not answering | as C14's "otherwise", and the node's last word on its reader is `absent` | IDLE | "The tag reader is not answering, so no tag will read. Pick the jar by hand. To bring the reader back, unplug the counter node for five seconds and plug it back in." A jar that weighs like no other still starts by weight (C14) |

A feed that was cancelled or saved leaves the tag on the reader spent: it
has to be lost and read again (the jar lifted off and put back) to arm.

### T. Giving, removing and putting back a jar's tag (`routes/station.give_tag`, `jar_ident`)

No request about a tag ends in silence, a bare error page, or a button
greyed for good. `tests/test_tag_reader_down.py`.

| # | State | Event | Exact criteria | Next state | What the baker sees |
| --- | --- | --- | --- | --- | --- |
| T1 | any page | the node says `nfc absent` | a counter node heard from in the last minute whose last word on its reader is `absent` | reader down | home: "The counter's tag reader is not answering" at the top; the picker: the same, and "pick the jar by hand"; a jar's tag section: the line under "Tag" in red; any tag it held is forgotten. Cleared by `nfc ready` or a tag read |
| T2 | tag section | "Give this tag to ..." reaches the server | no tag on the reader as the request arrives | same | back on the same page with why, above the button: the reader is not answering (`?tag=down`), or it is and nothing was held to it (`?tag=none`). Nothing changes. Never an error page |
| T3 | tag section | "Give this tag to ..." | a tag was read, last heard of more than 12 s ago (`TAG_STALE_S`) | same | as T2 `none`: a tag nobody has heard of lately is not given |
| T4 | tag section | "Give this tag to ..." | a tag on the reader | jar has that tag | the tag leaves whatever jar or supply had it; the reader's own line follows at once |
| T5 | tag section | "Remove the tag" | the jar has a tag | jar has none; the tag is remembered | "Put back the tag it had (uid)" appears. With the reader down the section says a removed tag can be put back but no other can be given |
| T6 | tag section | "Put back the tag it had" | the remembered tag is nobody's now | jar has it again | needs no reader. If the tag has since been given to something else (`?tag=taken`) or there is none (`?tag=gone`), the page says so and nothing changes |
| T7 | tag section | a button is pressed and no answer comes | 10 s (`data-answer-within`) | same | the buttons come back and "Zakvaska did not answer, so nothing may have changed. Reload the page and try again." A button waiting for a tag shows a not-allowed cursor, never a busy one: busy is only while its own form is being sent |
| T8 | any page with a tag button | the page's stream stops | no picture from the app for 8 s (it sends one at least every 2 s) | lost touch | "This page has lost touch with Zakvaska ..."; the button is greyed and the tag last shown is no longer offered. Comes back by itself with the stream |

### D. The feed (`station.Session`)

Every step but SUMMARY is announced by its card (a banner) and weighed after
it; a step that weighed to a target shows a tick before the next card. While
a card or a tick is up nothing is judged and a double tap does nothing; a
tap on the screen moves it on.

| # | State | Event | Exact criteria | Next state | What is said or done |
| --- | --- | --- | --- | --- | --- |
| D1 | ASK, old jar on | double tap, or "This jar" | double tap with the jar on the scale | DISCARD | "Feeding in this jar" |
| D2 | ASK, old jar on | "A clean jar" pressed | button | JAR_ON clean, old jar to come off | "Take it off, then the clean jar on" |
| D3 | ASK, old jar on | jar lifted | reading under 20 g | ASK, scale empty | "Now put the empty jar on. Or put it back." |
| D4 | ASK, scale empty | old jar put back | at rest within 8 g of what it read when asked | ASK, old jar on | still asking |
| D5 | ASK, scale empty | an empty jar put on | steady, and looks like an empty jar | STARTER | the clean jar is weighed there and then; opening card |
| D6 | ASK, scale empty | some other weight put on | steady, at least 20 g, not D4, not D5 | ASK, unknown jar on | "That does not weigh like an empty jar." |
| D7 | ASK, unknown jar on | double tap, or "A clean jar" | double tap with it on the scale | STARTER | taken as the clean jar at what it weighs; written down as accepted |
| D8 | CLEAR | scale empty | empty scale for 0.6 s | JAR_ON | |
| D9 | CLEAR | scale off zero | at rest, between 2 g and 30 g from zero, or below zero | CLEAR | the app zeroes the scale (at most once in 3 s) |
| D10 | CLEAR | something on it | at rest above 30 g | CLEAR, asking | "Something is still on it." Button: "It is the jar" |
| D11 | CLEAR, asking | double tap, or the button | double tap with it on the scale | JAR_ON | written down as skipped |
| D12 | JAR_ON (this jar) | jar on | steady, contents at least -5 g | DISCARD | |
| D13 | JAR_ON (this jar) | too light | at rest, above 4 g, contents under -5 g | JAR_ON | "Lighter than this jar weighs empty." |
| D14 | JAR_ON (clean) | empty jar on | steady, at least 20 g, not more than 40 g over the jar's recorded empty weight (any weight if it has none) | STARTER | its weight becomes the jar's empty weight when the feed is saved |
| D15 | JAR_ON (clean) | heavy jar on | at rest, more than 40 g over the recorded empty weight | JAR_ON, asking | "Is this one empty?" Button: "It is empty" |
| D16 | JAR_ON (clean), asking | double tap, or the button | double tap with it on the scale | STARTER | taken at what it weighs |
| D17 | JAR_ON (clean), old jar still on | old jar lifted | reading under 20 g | JAR_ON (clean) | |
| D18 | DISCARD | on target | steady, contents within 2 g of what is kept | WATER | tick |
| D19 | DISCARD | too much out | at rest, contents more than 2 g under | DISCARD, asking | "Short by ..." Button: "Carry on" |
| D20 | DISCARD, asking | double tap, or the button | double tap; what rested there before the taps is what is kept | WATER | |
| D21 | STARTER | on target | steady, added within 2 g of what is kept | WATER | tick |
| D22 | STARTER | over | at rest, more than 2 g over | STARTER, asking | Button: "Carry on" |
| D23 | STARTER, asking | double tap, or the button | as D20 | WATER | |
| D24 | WATER or FLOUR | poured | steady, added at least target - 2 g, and not far over | MIX (after water), next FLOUR, or STIR (after the last flour) | tick; over is kept and said |
| D25 | WATER or FLOUR | far over | at rest, over by more than 10 g and more than a quarter of the target | same, asking | "If that is a hand, take it off." Button: "Carry on" |
| D26 | WATER or FLOUR, asking | double tap, or the button | double tap; what rested there before the taps is what went in | as D24 | written down as accepted over |
| D27 | WATER or FLOUR | ingredient tag read | the one the step expects (any water at WATER) | same | its name on the card and the scale |
| D28 | WATER or FLOUR | ingredient tag read | any other ingredient | same, blocked | "Wrong one." Nothing is counted until the right one is read or "Use it anyway" is pressed on the screen. A double tap does nothing here. |
| D29 | MIX or STIR | double tap, or "Done" | double tap | FLOUR (after MIX), SUMMARY (after STIR) | called for again every 20 s while the jar sits still |
| D30 | SUMMARY | double tap, or "Save" | double tap | SAVED | the feeding is written, once |
| D31 | DISCARD .. STIR | jar lifted | reading more than 5 g under the jar's empty weight | same, paused | nothing is judged; at MIX and STIR a lift is just stirring |
| D32 | any, paused | jar back | at rest, contents at least -5 g | same | carries on from the weight it had |
| D33 | DISCARD .. STIR | tare | the scale was zeroed by its button | same | what it read the moment before is carried: nothing weighed changes |
| D34 | DISCARD .. STIR | link down then up | the first reading at rest after the new link is nearer zero than what it last read | same | the scale switched on under the jar: the difference is carried |
| D35 | DISCARD .. STIR | link down then up | that reading is nearer what it last read | same | the link only dropped: taken as it is |
| D36 | any | link down | no readings | same | the card says the scale is asleep; the feed waits, up to an hour |
| D37 | any but SAVED | another jar's tag read | a jar tag that is not this feed's jar | same, stopped | "That is Old Rye." Nothing moves, the scale is no button, until this jar's tag is read or "It is this jar" is pressed on the screen |
| D38 | any | this jar's tag read | | same | frees D37; otherwise nothing |
| D39 | any | tag lost | | same | nothing: a tap is a moment |
| D40 | any | weight changes while a card or tick is up | | same | not judged; the card goes once its time is up and the scale is at rest |
| D41 | any but SAVED | "Cancel" | button | no feed | nothing is saved |
| D42 | any | nobody looks | no page has asked for an hour | no feed | nothing is saved |
