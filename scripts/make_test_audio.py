#!/usr/bin/env python3
"""Generate a synthetic two-track French meeting for pipeline testing.

Two macOS TTS voices play Me (mic.wav) and Them (sys.wav). Each track carries
silence while the other side speaks, exactly like a real dual-track capture, so
the merge stage's interleaving can be validated against a known script.

This validates pipeline *mechanics* (timestamps, merge, labels, archive), not
transcription accuracy — that needs a real meeting.

Usage: python3 scripts/make_test_audio.py <output-dir>
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import wave
from pathlib import Path

RATE = 48_000
SAMPLE_WIDTH = 2  # PCM16

ME_VOICE = "Eddy (French (France))"
THEM_VOICE = "Jacques"

GAP_S = 1.2          # pause between utterances
LONG_PAUSE_S = 8.0   # one long silence mid-meeting: silence must not break anything

# (speaker, text) — includes the glossary terms Berthollet / Studio Méridien / Camille.
DIALOGUE = [
    ("me",   "Bonjour Camille, est-ce que tu m'entends bien ?"),
    ("them", "Oui, très bien. On peut commencer."),
    ("me",   "Parfait. Alors, premier point : l'avancement du projet Berthollet. "
             "Nous avons terminé la phase de cadrage la semaine dernière."),
    ("them", "Très bien. Est-ce que le budget a été validé par la direction ?"),
    ("me",   "Pas encore. La réunion de validation est prévue jeudi prochain avec Studio Méridien."),
    ("them", "D'accord. Il faudra présenter le calendrier de livraison à ce moment-là."),
    ("PAUSE", ""),
    ("me",   "Oui, je prépare un document de synthèse pour mercredi soir."),
    ("them", "Parfait. Deuxième point : le recrutement. "
             "Nous avons reçu douze candidatures pour le poste d'ingénieur."),
    ("me",   "C'est une bonne nouvelle. Combien d'entretiens sont déjà planifiés ?"),
    ("them", "Quatre pour l'instant, deux lundi et deux mardi."),
    ("me",   "Très bien. Je participerai aux entretiens de lundi matin."),
    ("them", "Merci. Dernier point : la migration des serveurs est reportée au mois de septembre."),
    ("me",   "Entendu. On récapitule tout ça dans le compte rendu. Merci Camille, bonne journée."),
    ("them", "Merci, à bientôt."),
]


def synthesize(text: str, voice: str, workdir: Path, index: int) -> bytes:
    """One utterance -> 48 kHz mono PCM16 frames."""
    aiff = workdir / f"utt-{index}.aiff"
    wav = workdir / f"utt-{index}.wav"
    subprocess.run(["say", "-v", voice, "-o", str(aiff), text], check=True)
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(aiff),
         "-ar", str(RATE), "-ac", "1", "-sample_fmt", "s16", str(wav)],
        check=True,
    )
    with wave.open(str(wav), "rb") as f:
        assert f.getframerate() == RATE and f.getnchannels() == 1
        return f.readframes(f.getnframes())


def silence(seconds: float) -> bytes:
    return b"\x00" * (int(seconds * RATE) * SAMPLE_WIDTH)


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    out_dir = Path(sys.argv[1])
    out_dir.mkdir(parents=True, exist_ok=True)

    mic: list[bytes] = []   # Me
    sys_: list[bytes] = []  # Them
    schedule: list[str] = []
    cursor = 0.0

    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        for index, (speaker, text) in enumerate(DIALOGUE):
            if speaker == "PAUSE":
                mic.append(silence(LONG_PAUSE_S))
                sys_.append(silence(LONG_PAUSE_S))
                cursor += LONG_PAUSE_S
                continue
            voice = ME_VOICE if speaker == "me" else THEM_VOICE
            frames = synthesize(text, voice, workdir, index)
            duration = len(frames) / (RATE * SAMPLE_WIDTH)
            active, idle = (mic, sys_) if speaker == "me" else (sys_, mic)
            active.append(frames)
            idle.append(silence(duration))
            schedule.append(f"{cursor:7.2f}s  {speaker:4s}  {text[:60]}")
            cursor += duration
            mic.append(silence(GAP_S))
            sys_.append(silence(GAP_S))
            cursor += GAP_S

    for name, chunks in (("mic.wav", mic), ("sys.wav", sys_)):
        with wave.open(str(out_dir / name), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(SAMPLE_WIDTH)
            f.setframerate(RATE)
            f.writeframes(b"".join(chunks))

    (out_dir / "schedule.txt").write_text("\n".join(schedule) + "\n")
    print(f"wrote {out_dir}/mic.wav and sys.wav — {cursor:.1f}s total")
    print("ground truth in schedule.txt")


if __name__ == "__main__":
    main()
