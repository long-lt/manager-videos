import numpy as np, wave
sr, dur = 44100, 29
t = np.linspace(0, dur, sr * dur, endpoint=False)
drone = sum(np.sin(2 * np.pi * f * t) for f in (55, 82.5, 110)) * 0.08
audio = drone * (0.8 + 0.2 * np.sin(2 * np.pi * 0.15 * t))
for s in (0, 4, 9, 14, 19, 24):           # scene boundaries of Fluorine (6 scenes)
    n = int(sr * 0.6)
    tt = np.arange(n) / sr
    ping = np.sin(2 * np.pi * 1175 * tt) * np.exp(-6 * tt) * 0.25
    i = int(s * sr)
    audio[i:i + n] += ping[:len(audio) - i]
audio *= np.clip((dur - t) / 1.5, 0, 1)
pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
with wave.open('audio.wav', 'wb') as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
    w.writeframes(pcm.tobytes())
print('peak dBFS', 20*np.log10(np.abs(audio).max()), 'rms dBFS', 20*np.log10(np.sqrt((audio**2).mean())))
