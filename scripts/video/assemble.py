"""Make the video of demos/video/SCRIPT.md: the film, the voice and captions.

    python scripts/video/assemble.py [--voice FOLDER] [--guide] [--from S --to S]
    python scripts/video/assemble.py --stills 5,12.5 --out FOLDER

The voice is one file per section, 1.wav to 8.wav (or .mp3, .m4a, .flac). Each
section lasts as long as its voice, and film.js gets the start of each spoken
sentence, so the pictures follow the voice. A section without a voice is silent
at a normal pace of speech. Captions come from the quoted lines of the script.

Needs Node with Playwright, and ffmpeg or `pip install imageio-ffmpeg`.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..')
VIDEO = os.path.join(ROOT, 'demos', 'video')
FPS = 30
BREATH = 0.7                    # seconds of quiet after each section
PACE = 155 / 60                 # words a second, where there is no voice


def ffmpeg():
    found = shutil.which('ffmpeg')
    if not found:
        import imageio_ffmpeg
        found = imageio_ffmpeg.get_ffmpeg_exe()
    return found


def run(*args):
    done = subprocess.run([ffmpeg(), '-y', '-hide_banner', *map(str, args)],
                          capture_output=True, text=True, errors='replace')
    if done.returncode:
        sys.exit(done.stderr[-2000:])
    return done.stderr


def length(path):
    """Seconds of a clip or a voice file, measured by decoding it."""
    times = re.findall(r'time=(\d+):(\d+):([\d.]+)', run('-i', path, '-f', 'null', '-'))
    h, m, s = times[-1]
    return int(h) * 3600 + int(m) * 60 + float(s)


def spoken():
    """The text of each section, without the marks for the speaker."""
    text = open(os.path.join(VIDEO, 'SCRIPT.md'), encoding='utf-8').read()
    out = []
    for section in re.split(r'^## (?=\d+\. )', text, flags=re.M)[1:]:
        lines = [line[2:] for line in section.split('\n## ')[0].splitlines() if line.startswith('> ')]
        out.append(re.sub(r'\s*\*\*\(n\)\*\*', '', ' '.join(lines)))
    return out


def sentences(text):
    return re.findall(r'[^.?!:]+[.?!:]+(?=\s|$)', text)


def beats(text, voice, seconds):
    """When each sentence starts: by its share of the words, then moved to the
    end of the nearest pause in the voice."""
    parts, starts, at = sentences(text), [], 0
    words = sum(len(p.split()) for p in parts)
    for part in parts:
        starts.append(seconds * at / words)
        at += len(part.split())
    if voice:
        heard = run('-i', voice, '-af', 'silencedetect=noise=-35dB:d=0.22', '-f', 'null', '-')
        pauses = [float(x) for x in re.findall(r'silence_end: ([\d.]+)', heard)]
        for k in range(1, len(starts)):
            near = [x for x in pauses if abs(x - starts[k]) < 1.6 and x > starts[k - 1] + .4]
            if near:
                moved = min(near, key=lambda x: abs(x - starts[k]))
                # What follows moves along, so an early error does not add up.
                starts[k:] = [moved + (x - starts[k]) * (seconds - moved) / (seconds - starts[k]) for x in starts[k:]]
    return [round(x, 3) for x in starts]


def captions(sections, path):
    """One sentence at a time, from its beat to the next."""
    def stamp(t):
        ms = round(t * 1000)
        return '%02d:%02d:%02d,%03d' % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)
    n, out = 0, []
    for section in sections:
        ends = section['beats'][1:] + [section['voice']]
        for part, a, b in zip(sentences(section['text']), section['beats'], ends):
            n += 1
            out.append(f"{n}\n{stamp(section['start'] + a)} --> {stamp(section['start'] + b)}\n{part.strip()}\n")
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(out))


def guide(texts, folder):
    """The computer's own voice (Windows), so that a rough cut can be heard."""
    for n, text in enumerate(texts, 1):
        with open(os.path.join(folder, f'{n}.txt'), 'w', encoding='utf-8') as f:
            f.write(text)
    subprocess.run(['powershell', '-NoProfile', '-Command',
                    'Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.Rate = 1; '
                    f'1..{len(texts)} | ForEach-Object {{ $s.SetOutputToWaveFile("{folder}\\$_.wav"); '
                    f'$s.Speak([IO.File]::ReadAllText("{folder}\\$_.txt")) }}; $s.Dispose()'], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--voice', default=os.path.join(VIDEO, 'voice'))
    parser.add_argument('--out', default=os.path.join(VIDEO, 'out', 'chameleon.mp4'))
    parser.add_argument('--guide', action='store_true', help="read missing sections with the computer's voice")
    parser.add_argument('--from', dest='first', type=float, default=0)
    parser.add_argument('--to', dest='last', type=float)
    parser.add_argument('--stills', help='only pictures at these seconds, such as 5,12.5')
    args = parser.parse_args()
    texts = spoken()

    with tempfile.TemporaryDirectory() as tmp:
        if args.guide:
            guide(texts, tmp)
        timing, sound, start = [], [], 0.0
        for n, text in enumerate(texts, 1):
            voice = next((p for e in ('wav', 'mp3', 'm4a', 'flac') for p in [os.path.join(args.voice, f'{n}.{e}')]
                          if os.path.exists(p)), os.path.join(tmp, f'{n}.wav') if args.guide else None)
            seconds = length(voice) if voice else len(text.split()) / PACE
            total = round((seconds + BREATH) * FPS) / FPS       # whole frames: picture and sound stay together
            timing.append({'start': round(start, 4), 'total': total, 'voice': seconds, 'text': text,
                           'beats': beats(text, voice, seconds)})
            wav = os.path.join(tmp, f'part{n}.wav')
            source = ['-i', voice] if voice else ['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=mono']
            level = 'loudnorm=I=-16:TP=-1.5,' if voice else ''
            run(*source, '-af', f'{level}aresample=48000,apad', '-t', f'{total:.4f}', '-ac', 1, wav)
            sound.append(wav)
            start += total
            print(f"section {n}: from {timing[-1]['start']:6.1f} s, {total:5.1f} s, {len(text.split())} words, "
                  f"{len(timing[-1]['beats'])} pictures" + ('' if voice else ', no voice'))
        plan = os.path.join(tmp, 'timing.json')
        with open(plan, 'w', encoding='utf-8') as f:
            json.dump(timing, f)
        film = ['node', os.path.join(ROOT, 'scripts', 'video', 'film.cjs'), plan]
        if args.stills:
            os.makedirs(args.out, exist_ok=True)
            sys.exit(subprocess.run([*film, args.out, 'stills', args.stills]).returncode)
        picture = os.path.join(tmp, 'film')
        last = args.last or start
        subprocess.run([*film, picture, ffmpeg(), str(args.first), str(last)], check=True)
        with open(os.path.join(tmp, 'a.txt'), 'w') as f:
            f.writelines(f"file '{os.path.basename(p)}'\n" for p in sound)
        srt = os.path.splitext(args.out)[0] + '.srt'
        captions(timing, srt)
        cut = ['-ss', args.first, '-t', last - args.first]
        run('-f', 'concat', '-i', picture + '.txt', *cut, '-f', 'concat', '-i', os.path.join(tmp, 'a.txt'),
            *cut, '-i', srt, '-map', '0:v', '-map', '1:a', '-map', '2:s', '-c:v', 'copy', '-c:a', 'aac', '-b:a', '160k',
            '-c:s', 'mov_text', '-metadata:s:s:0', 'language=eng', '-movflags', '+faststart', args.out)
    print(f'{args.out}: {length(args.out):.1f} s; captions in {os.path.basename(srt)}')


if __name__ == '__main__':
    main()
