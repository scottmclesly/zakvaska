# Log 3: Cracked the scale

The kitchen scale talks now. Not to the VeSync app, to me.

Quick recap: I want the counter to know how much flour and starter just went
into the jar without me typing it in. I already own a Cosori "smart" nutrition
scale, so the plan was to read it over Bluetooth and skip the app entirely.

## It was the wrong scale (sort of)

I went in expecting an easy afternoon. Etekcity's nutrition scale got taken
apart years ago: service `0x1910`, connect, subscribe, weight falls out. Cosori
and Etekcity are the same company, so, same thing, right?

Nope. Mine shows up with service `0xFFF0` instead and three characteristics that
all just say "V1.0" when you read them. Same name on the box, completely
different generation inside.

## It won't say a word until you shake hands

I connected, subscribed to everything, put a nickel on it, took it off, put a
cup of water on it. Five minutes of dead silence. The display was happily
showing numbers the whole time. Over the air: nothing.

Turns out it's waiting for a handshake. Two messages:

1. A tiny key exchange. Diffie-Hellman with a 16-bit prime, which is adorable.
2. A "bind" that hands over a random IV.

After that, everything is AES-128 encrypted with the key you just agreed on.
It's not serious security (the scale's own address is one of the ingredients,
and it broadcasts that), but it's exactly enough to make a quiet scale look
like a dead one.

I did not figure that handshake out myself. Huge credit to
[Chreece/HA-Vesync-BT](https://github.com/Chreece/HA-Vesync-BT), a Home
Assistant integration for this exact scale, which documents the whole thing. I
checked it against my scale byte for byte and it holds up.

## Then it won't shut up

Once you're in, it sends the weight about 11 times a second, whether anything
is changing or not. Seven bytes: a sign, the weight, the unit, and a "settled"
flag that goes up about a second after the number stops moving.

Things I learned the fun way:

- It sends whatever unit the display is in. In ounces it only resolves a tenth
  of an ounce, which is nearly 3 grams. So: grams only, and the counter node
  tells the scale to switch if it finds it in anything else. That command works.
- Tare works from my side too. I can zero the scale from the laptop, which felt
  like a magic trick the first time.
- Negative weights get their own sign byte. Tare a cup, lift it off, and you get
  an honest -518 g.

Test weights were a nickel (5 g on the nose) and a cup of water. Every number
off the air matched the display.

## The 2-minute nap

Leave it alone for two minutes and it switches off. No goodbye, it just stops
talking mid-sentence and the connection times out a few seconds later. While
it's asleep it doesn't advertise at all, so you can't wake it remotely.
Somebody has to poke it.

The good news: poke it and it's back and streaming in two or three seconds. And
the nap length is a setting. I bumped mine to five minutes.

## What's next

The firmware for the counter node is written: scan for the scale, do the
handshake, and turn that firehose into one event per settled weight. All the
protocol code is tested on the laptop against real recordings. It builds for
the C3 and the C6. It has not touched a real board yet, so the next log is
either a victory lap or a list of things I got wrong.

After that: the NFC reader, so the counter knows *which* jar is on the scale.
