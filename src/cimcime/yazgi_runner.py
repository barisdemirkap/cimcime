"""Runs inside the yazgi venv (not the cimcime env), via `python -I`. argv: text_file out_wav voice."""
import sys

import numpy as np
import soundfile as sf
from yazgi_tts import YazgiTTS

text = open(sys.argv[1], encoding="utf-8").read().strip()
audio = YazgiTTS().say(text, voice=sys.argv[3])
a, sr = (audio[0], audio[1]) if isinstance(audio, tuple) else (audio, 24000)
sf.write(sys.argv[2], np.asarray(a, dtype="float32"), sr)
