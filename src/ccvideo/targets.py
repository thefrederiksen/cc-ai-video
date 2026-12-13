"""Output targets: a frame size, an encode profile, and a caption style.

These were three sets of magic numbers spread across four renderers. They differ for real
reasons, and naming those reasons is the whole value of this module.

FRAME SIZES are where the video is going. Nothing else about them is interesting.

ENCODE PROFILES differ because the PICTURE differs:

  stills   A narrated slideshow of screenshots under a slow zoom. 30 fps, because at 15 the
           zoom steps visibly, and CRF 26, which keeps small UI text crisp while it moves. Speech
           is mono so the audio track is mono. (Until 23 Oct 2026 this was 15 fps and CRF 30 on
           the reasoning that the picture barely moves - but it does move, and with ffmpeg's
           zoompan doing the moving it shook. A viewer saw it; the assembler now draws the zoom
           at sub-pixel precision. Files are about 2.5 times larger: 4:27 went 15 MB to 47 MB.)
  footage  Real recorded video. 30 fps and a much lower CRF, because motion at CRF 30 smears,
           and stereo because the source is stereo.
  voice    A recorded voice with no picture - narration read to a script. 48 kHz mono, so it
           drops straight under a video edit without a resample, and a high bitrate because
           the voice IS the product.
  motion   Cut footage with a music bed under it. Like footage, but a lower CRF and a higher
           audio bitrate: a bed under speech is where compression artefacts are audible.

CAPTION STYLES differ because the READER differs, and all three are deliberate:

  centre   2 to 4 words at the vertical centre, one word coloured. For a short that is read
           rather than heard, scrolling past at arm's length.
  strip    Up to 7 words in two lines above a footer. For a short where the footage is the
           subject and the captions support it.
  full     Whole transcript segments. For a long video where the captions are an accessibility
           track, not a design element.
"""

# THE FADE IS PART OF THE CUT.
#
# Every joined clip is faded in and out by this much so the seams do not click. That fade sits
# ON TOP of the last words of the clip, and it does not care whether they are words: it will
# take a whole word to silence if the word is shorter than the fade and butts against the cut.
#
# That is not hypothetical. A shipped short ended on "the most lines of" - the word "code" was
# there in the source, the cut landed on a correct word boundary, and a 0.25 second fade-out
# over a 0.24 second final word deleted it. Every check that reads word timings called the cut
# clean, because at the word level it WAS clean.
#
# So this number and the silence a cut edge is required to have are ONE constraint, not two.
# `clean_edge` takes this value rather than a slack of its own, so raising the fade for a nicer
# feel automatically raises what a cut edge must prove. Change it in one place, or not at all.
JOIN_FADE = 0.07

SIZES = {
    "desktop": (1920, 1080),
    # 4K, for YouTube. YouTube picks its streaming bitrate partly by the UPLOAD's resolution: a
    # 1080p upload of flat dark graphics was served at 450-850 kbps at 1080p and looked soft on
    # a desktop. The same picture uploaded at 2160p is given YouTube's higher tier, which a
    # viewer sees even when watching at 1080p.
    "uhd": (3840, 2160),
    "phone": (1080, 1920),
}

PROFILES = {
    "stills": {
        "fps": 30,
        "crf": "26",
        "preset": "slow",
        "tune": None,
        # The narration is the whole point of a narrated video, so it is never starved. At 72k mono
        # two AAC generations (segment, then the join) left the 4-16 kHz band only ~4 dB above the
        # codec's own noise: every s, t and breath came out as static, and the owner heard it.
        # At 192k the same band is 27-29 dB clean (measured on a real narration, 25 Nov 2026).
        "audio_kbps": "192k",
        "sample_rate": "44100",
        "channels": "1",
    },
    "footage": {
        "fps": 30,
        "crf": "20",
        "preset": "medium",
        "tune": None,
        "audio_kbps": "160k",
        "sample_rate": "44100",
        "channels": "2",
    },
    # A master for YouTube: it re-encodes everything, so what we hand it should lose nothing
    # it can see. CRF 20 on dark gradients with glow gave visible banding and 1.3 Mbps.
    "master": {
        "fps": 30,
        "crf": "14",
        "preset": "slow",
        "tune": None,
        # 256k, not 192k (2 Dec 2026). ffmpeg's AAC at 192k both ADDED a click to a clean narration
        # (AI News 2 Dec, 2:17.18, 51x) and HID real ones (23 of a narration's 27). At 256k, four
        # narrations came through with no click added and the real ones still there for the gate.
        "audio_kbps": "256k",
        "sample_rate": "48000",
        "channels": "2",
    },
    "voice": {
        "fps": 0,
        "crf": None,
        "preset": None,
        "tune": None,
        "audio_kbps": "192k",
        "sample_rate": "48000",
        "channels": "1",
    },
    "motion": {
        "fps": 30,
        "crf": "19",
        "preset": "medium",
        "tune": None,
        "audio_kbps": "192k",
        "sample_rate": "48000",
        "channels": "2",
    },
}

# ---------------------------------------------------------------- THE ONE LOUDNESS

# EVERY TARGET PUBLISHES AT THE SAME LEVEL, AND IT IS NOT A PARAMETER. The owner's ruling,
# 5 November 2026, after he listened to a video of his own voice and said it was too loud.
#
# It was. Four numbers were in play and nothing reconciled them: the narration tool mastered at
# -23 LUFS, this table said -14 for three targets, -16 for narration and NOTHING for the two
# tutorial targets, and the quality gate passed only -20 to -11 LUFS - so audio at the master's
# own level failed its own check for being too QUIET. With no number to go on, the seat building
# that video typed one by hand. It guessed about 6 dB over the master and took three renders.
#
# -18 LUFS is within a third of a decibel of the one video of his voice he has listened to,
# approved and published: it measures -17.7 LUFS, true peak -0.5 dBTP. The platforms normalise
# to roughly -14 and turn louder uploads DOWN rather than quiet ones up, so -18 is played as
# delivered and nothing of his is squeezed. A FOOTAGE video with a music bed also publishes
# here; if footage ever wants its own louder number, that is a second decision and his to make.
PUBLISHED_LUFS = -18.0
# The ceiling. HELD by measurement, never merely requested - see level.py, which explains what
# asking for it got us.
PUBLISHED_TP = -1.5
# What the gate allows around the number. Wide enough for a lossy encode and the limiter's own
# few tenths, narrow enough that a guessed level cannot pass.
PUBLISHED_BAND = 1.5

# Where a finished file is going, and what that place expects.
TARGETS = {
    "youtube": {"size": "desktop", "profile": "footage", "captions": "full",
                "loudness": PUBLISHED_LUFS, "max_seconds": None},
    # 1080p at master quality: dark gradients with glow show banding at the footage CRF.
    "youtube-master": {"size": "desktop", "profile": "master", "captions": "full",
                       "loudness": PUBLISHED_LUFS, "max_seconds": None},
    "youtube-uhd": {"size": "uhd", "profile": "master", "captions": "full",
                    "loudness": PUBLISHED_LUFS, "max_seconds": None},
    "shorts": {"size": "phone", "profile": "footage", "captions": "centre",
               "loudness": PUBLISHED_LUFS, "max_seconds": 60.0},
    "linkedin": {"size": "phone", "profile": "footage", "captions": "strip",
                 "loudness": PUBLISHED_LUFS, "max_seconds": 600.0},
    # The narrated slideshow, in both shapes. These two are what the assembler builds.
    "tutorial-desktop": {"size": "desktop", "profile": "stills", "captions": "full",
                         "loudness": PUBLISHED_LUFS, "max_seconds": None},
    "tutorial-phone": {"size": "phone", "profile": "stills", "captions": "full",
                       "loudness": PUBLISHED_LUFS, "max_seconds": None},
    # A narration track: voice takes cut and joined, no picture. Written as .wav or .m4a with
    # an .srt sidecar built from the same word timings as the cuts. The pictures go on
    # afterwards, timed to it.
    "narration": {"size": None, "profile": "voice", "captions": "full",
                  "loudness": PUBLISHED_LUFS, "max_seconds": None, "audio_only": True},
}


def size(name):
    if name not in SIZES:
        raise SystemExit("unknown size %r - have %s" % (name, ", ".join(sorted(SIZES))))
    return SIZES[name]


def profile(name):
    if name not in PROFILES:
        raise SystemExit("unknown encode profile %r - have %s" % (name, ", ".join(sorted(PROFILES))))
    return PROFILES[name]


def target(name):
    if name not in TARGETS:
        raise SystemExit("unknown target %r - have %s" % (name, ", ".join(sorted(TARGETS))))
    row = dict(TARGETS[name])
    row["name"] = name
    row["width"], row["height"] = size(row["size"]) if row["size"] else (0, 0)
    row["audio_only"] = bool(row.get("audio_only"))
    row["encode"] = profile(row["profile"])
    return row


def video_args(prof):
    """The libx264 arguments for an encode profile."""
    args = ["-c:v", "libx264", "-preset", prof["preset"]]
    if prof["tune"]:
        args += ["-tune", prof["tune"]]
    args += ["-crf", prof["crf"], "-pix_fmt", "yuv420p", "-r", str(prof["fps"])]
    return args


def audio_args(prof):
    return ["-c:a", "aac", "-b:a", prof["audio_kbps"],
            "-ar", prof["sample_rate"], "-ac", prof["channels"]]
