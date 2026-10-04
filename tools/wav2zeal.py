#!/usr/bin/env python3
# Convert WAV files to the Zeal raw sound format (.zsd) for the VideoBoard sound sample table.
# Input: mono PCM WAV, 8-bit (unsigned) or 16-bit (signed, little-endian).
# Output: the raw samples with no header. 8-bit stays unsigned; 16-bit stays signed unless
# --unsigned is given. The VideoBoard plays them at 44091 / (divider + 1) Hz, divider being 0-255.
# Usage: sfx2zeal.py input.wav --out output.zsd
# Exit codes: 0 success, 1 I/O error, 2 bad arguments, 3 unsupported WAV file.
import argparse
import collections
import os
import struct
import sys

ZEAL_BASE_RATE = 44091  # Hz, the sample rate is this divided by (divider + 1)
ZEAL_DIVISORS = 256     # divider is 8 bits, so divider + 1 is 1-256
RATE_TOLERANCE = 0.02   # warn when the closest Zeal rate differs from the WAV rate by more than this

EXIT_IO = 1
EXIT_FORMAT = 3

WAVE_FORMAT_PCM = 0x0001
WAVE_FORMAT_EXTENSIBLE = 0xFFFE
FORMAT_NAMES = {
    0x0001: "PCM",
    0x0002: "Microsoft ADPCM",
    0x0003: "IEEE float",
    0x0006: "A-law",
    0x0007: "mu-law",
    0x0011: "IMA ADPCM",
    0x0055: "MPEG layer 3",
}

Wav = collections.namedtuple("Wav", "format_tag channels rate bits block_align data")


class WavError(Exception):
    pass


def warn(message):
    print(f"warning: {message}", file=sys.stderr)


def parse_wav(data):
    if len(data) < 12:
        raise WavError(f"file is too small to be a WAV file ({len(data)} bytes)")
    riff, _size, wave_id = struct.unpack_from("<4sI4s", data, 0)
    if riff in (b"RF64", b"BW64"):
        raise WavError("RF64/BW64 files are not supported")
    if riff != b"RIFF" or wave_id != b"WAVE":
        raise WavError(f"missing RIFF/WAVE header (found {riff!r} and {wave_id!r})")

    fmt = None
    pcm = None
    pos = 12
    while pos + 8 <= len(data) and (fmt is None or pcm is None):
        chunk_id, size = struct.unpack_from("<4sI", data, pos)
        body = pos + 8
        if chunk_id == b"fmt ":
            if size < 16 or body + size > len(data):
                raise WavError("fmt chunk is truncated")
            fmt = data[body:body + size]
        elif chunk_id == b"data":
            if body + size > len(data):
                warn(f"data chunk claims {size} bytes but only {len(data) - body} are present")
            pcm = data[body:body + size]
        pos = body + size + (size & 1)  # chunks are padded to an even size

    if fmt is None:
        raise WavError("no fmt chunk found")
    if pcm is None:
        raise WavError("no data chunk found")

    tag, channels, rate, _byte_rate, block_align, bits = struct.unpack_from("<HHIIHH", fmt, 0)
    if tag == WAVE_FORMAT_EXTENSIBLE:
        if len(fmt) < 40:
            raise WavError("WAVE_FORMAT_EXTENSIBLE fmt chunk is truncated")
        # The real format is the first two bytes of the SubFormat GUID
        tag = struct.unpack_from("<H", fmt, 24)[0]
    return Wav(tag, channels, rate, bits, block_align, pcm)


def describe(wav):
    name = FORMAT_NAMES.get(wav.format_tag, f"unknown format 0x{wav.format_tag:04X}")
    channels = {1: "mono", 2: "stereo"}.get(wav.channels, f"{wav.channels} channels")
    sign = ""
    if wav.format_tag == WAVE_FORMAT_PCM:
        sign = " unsigned" if wav.bits == 8 else " signed" if wav.bits == 16 else ""
    return f"{name}, {channels}, {wav.bits}-bit{sign}, {wav.rate} Hz"


def zeal_divisor(rate):
    return int(round(ZEAL_BASE_RATE / rate))


def check_format(wav):
    problems = []
    if wav.format_tag != WAVE_FORMAT_PCM:
        name = FORMAT_NAMES.get(wav.format_tag, "unknown")
        problems.append(f"encoding is {name} (format tag 0x{wav.format_tag:04X}); "
                        "only uncompressed PCM is supported")
    if wav.channels != 1:
        problems.append(f"{wav.channels} channels; only mono is supported, mix down to one channel")
    if wav.bits not in (8, 16):
        problems.append(f"{wav.bits}-bit samples; only 8-bit and 16-bit are supported")
    elif wav.block_align != wav.channels * wav.bits // 8:
        problems.append(f"block align is {wav.block_align} but {wav.channels} channel(s) of "
                        f"{wav.bits}-bit samples need {wav.channels * wav.bits // 8}")
    if wav.rate == 0:
        problems.append("sample rate is 0 Hz")
    elif not 1 <= zeal_divisor(wav.rate) <= ZEAL_DIVISORS:
        problems.append(f"sample rate {wav.rate} Hz is outside the supported range "
                        f"{ZEAL_BASE_RATE / ZEAL_DIVISORS:.1f}-{ZEAL_BASE_RATE} Hz")
    if not wav.data:
        problems.append("no sample data")
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Convert a mono 8-bit or 16-bit PCM WAV file to a Zeal raw sound (.zsd) file.",
        epilog="exit codes: 0 success, 1 I/O error, 2 bad arguments, 3 unsupported WAV file")
    parser.add_argument("input", help="input WAV file")
    parser.add_argument("-o", "--out", help="output file (default: input name with a .zsd extension)")
    parser.add_argument("--unsigned", action="store_true",
                        help="write 16-bit samples as unsigned instead of signed")
    args = parser.parse_args(argv)
    out_path = args.out or os.path.splitext(args.input)[0] + ".zsd"

    try:
        with open(args.input, "rb") as f:
            data = f.read()
    except OSError as e:
        print(f"error: cannot read {args.input}: {e.strerror}", file=sys.stderr)
        return EXIT_IO

    try:
        wav = parse_wav(data)
    except WavError as e:
        print(f"error: {args.input}: {e}", file=sys.stderr)
        return EXIT_FORMAT

    print(f"{args.input}: {describe(wav)}")
    problems = check_format(wav)
    if problems:
        print(f"error: {args.input} cannot be used for the Zeal sound table:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return EXIT_FORMAT

    width = wav.bits // 8
    samples = wav.data
    if len(samples) % width:
        warn(f"ignoring {len(samples) % width} trailing byte(s) that do not form a whole sample")
        samples = samples[:len(samples) - len(samples) % width]
    count = len(samples) // width

    if wav.bits == 8:
        mode = "SAMPLE_UINT8"
        if args.unsigned:
            warn("8-bit samples are always unsigned, ignoring --unsigned")
    elif args.unsigned:
        mode = "SAMPLE_UINT16"
        values = struct.unpack(f"<{count}h", samples)
        samples = struct.pack(f"<{count}H", *[v + 32768 for v in values])
    else:
        mode = "SAMPLE_SINT16"

    divisor = zeal_divisor(wav.rate)
    actual_rate = ZEAL_BASE_RATE / divisor
    error = (actual_rate - wav.rate) / wav.rate
    print(f"{count} samples, {count / wav.rate:.2f} s, Zeal mode {mode}")
    print(f"Zeal divider {divisor - 1}: {actual_rate:.1f} Hz ({error * 100:+.2f}% from the WAV rate)")
    if abs(error) > RATE_TOLERANCE:
        warn(f"closest Zeal rate is {abs(error) * 100:.1f}% off, so playback will be at the wrong pitch; "
             f"resample to {ZEAL_BASE_RATE} / N Hz (for example {ZEAL_BASE_RATE // 4} or "
             f"{ZEAL_BASE_RATE // 2} Hz)")

    try:
        with open(out_path, "wb") as f:
            f.write(samples)
    except OSError as e:
        print(f"error: cannot write {out_path}: {e.strerror}", file=sys.stderr)
        return EXIT_IO
    print(f"wrote {out_path} ({len(samples)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

