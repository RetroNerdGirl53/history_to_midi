import argparse
import os
import sqlite3
import shutil
import platform
import traceback
import json
from urllib.parse import urlparse
from midiutil import MIDIFile
import re

# --- Configuration ---
DEFAULT_BPM = 120
VELOCITY_BASE = 80
VELOCITY_MODULATION = 20
OUTPUT_FILENAME = "browser_history.mid"

# --- Music Theory Engine ---
MUSIC_THEORY = {
    'major':           [0, 2, 4, 5, 7, 9, 11],
    'natural_minor':   [0, 2, 3, 5, 7, 8, 10],
    'harmonic_minor':  [0, 2, 3, 5, 7, 8, 11],
    'melodic_minor':   [0, 2, 3, 5, 7, 9, 11],
    'major_pentatonic':[0, 2, 4, 7, 9],
    'minor_pentatonic':[0, 3, 5, 7, 10],
    'dorian':          [0, 2, 3, 5, 7, 9, 10],
    'phrygian':        [0, 1, 3, 5, 7, 8, 10],
    'lydian':          [0, 2, 4, 6, 7, 9, 11],
    'mixolydian':      [0, 2, 4, 5, 7, 9, 10],
    'locrian':         [0, 1, 3, 5, 6, 8, 10],
    'chromatic':       list(range(12))
}
NOTE_NAMES = {'C': 0, 'C#': 1, 'Db': 1, 'D': 2, 'D#': 3, 'Eb': 3, 'E': 4, 'F': 5, 'F#': 6, 'Gb': 6, 'G': 7, 'G#': 8, 'Ab': 8, 'A': 9, 'A#': 10, 'Bb': 10, 'B': 11}

def generate_euclidean_rhythm(steps, pulses):
    """Generates a Euclidean rhythm pattern using Bjorklund's algorithm."""
    if pulses > steps or pulses == 0:
        return [1] * steps if pulses > 0 else [0] * steps
    pattern = []; counts = []; remainders = []; divisor = steps - pulses
    remainders.append(pulses); level = 0
    while True:
        counts.append(divisor // remainders[level])
        remainders.append(divisor % remainders[level])
        divisor = remainders[level]; level += 1
        if remainders[level] <= 1: break
    counts.append(divisor)
    def build(level):
        if level == -1: pattern.append(0)
        elif level == -2: pattern.append(1)
        else:
            for _ in range(counts[level]): build(level - 1)
            if remainders[level] != 0: build(level - 2)
    build(level)
    return pattern[::-1]

def get_scale_notes(root_note, scale_name):
    """Generates all MIDI notes for a given scale across the entire MIDI range."""
    if scale_name not in MUSIC_THEORY: raise ValueError(f"Unknown scale: {scale_name}. Available: {list(MUSIC_THEORY.keys())}")
    root_midi = NOTE_NAMES[root_note.upper()]; scale_intervals = MUSIC_THEORY[scale_name]
    scale_notes = set()
    for octave in range(11):
        for interval in scale_intervals:
            note = (octave * 12) + root_midi + interval
            if 0 <= note <= 127: scale_notes.add(note)
    return sorted(list(scale_notes))

def snap_to_scale(pitch, scale_notes):
    """Finds the closest note in the scale to a given pitch."""
    if not scale_notes: return pitch
    return min(scale_notes, key=lambda note: abs(note - pitch))

def get_data_file_path(browser):
    """Gets the path to the browser history or bookmarks file."""
    system = platform.system()
    path = ""
    if browser == 'chrome':
        if system == 'Darwin': path = os.path.expanduser('~/Library/Application Support/Google/Chrome/Default/History')
        elif system == 'Windows': path = os.path.expanduser('~\\AppData\\Local\\Google\\Chrome\\User Data\\Default\\History')
        elif system == 'Linux': path = os.path.expanduser('~/.config/google-chrome/Default/History')
    elif browser == 'firefox':
        if system == 'Darwin': base_path = os.path.expanduser('~/Library/Application Support/Firefox/Profiles/')
        elif system == 'Windows': base_path = os.path.expanduser('~\\AppData\\Roaming\\Mozilla\\Firefox\\Profiles\\')
        elif system == 'Linux': base_path = os.path.expanduser('~/.mozilla/firefox/')
        else: raise NotImplementedError(f"Unsupported OS for Firefox: {system}")
        profiles = [d for d in os.listdir(base_path) if os.path.isdir(os.path.join(base_path, d))]
        if not profiles: raise FileNotFoundError(f"No Firefox profiles found in {base_path}")
        latest_profile = max(profiles, key=lambda p: os.path.getmtime(os.path.join(base_path, p)))
        path = os.path.join(base_path, latest_profile, 'places.sqlite')
    elif browser == 'opera':
        if system == 'Darwin': path = os.path.expanduser('~/Library/Application Support/com.operasoftware.Opera/Bookmarks')
        elif system == 'Windows': path = os.path.expanduser('~\\AppData\\Roaming\\Opera Software\\Opera Stable\\Bookmarks')
        elif system == 'Linux': path = os.path.expanduser('~/.config/opera/Bookmarks')
    elif browser == 'operagx':
        if system == 'Darwin': path = os.path.expanduser('~/Library/Application Support/com.operasoftware.OperaGX/Bookmarks')
        elif system == 'Windows': path = os.path.expanduser('~\\AppData\\Roaming\\Opera Software\\Opera GX Stable\\Bookmarks')
        elif system == 'Linux': path = os.path.expanduser('~/.config/operagx/Bookmarks')
    
    if not path or not os.path.exists(path):
        raise FileNotFoundError(f"Data file for {browser} not found at expected location: {path or 'N/A'}")
    return path

def fetch_history_data(db_path, browser):
    """Fetches browsing history from an SQLite database."""
    temp_db_path = "temp_history.sqlite"
    shutil.copy2(db_path, temp_db_path)
    conn = sqlite3.connect(temp_db_path)
    cursor = conn.cursor()
    if browser == 'chrome':
        query = "SELECT (visits.visit_time / 1000000) - 11644473600 AS visit_unix_time, urls.url, urls.visit_count FROM urls JOIN visits ON urls.id = visits.url ORDER BY visit_unix_time ASC;"
    else: # firefox
        query = "SELECT moz_historyvisits.visit_date / 1000000 AS visit_unix_time, moz_places.url, moz_places.visit_count FROM moz_places JOIN moz_historyvisits ON moz_places.id = moz_historyvisits.place_id ORDER BY visit_unix_time ASC;"
    try:
        cursor.execute(query)
        history_data = cursor.fetchall()
    finally:
        conn.close()
        os.remove(temp_db_path)
    return history_data

def fetch_bookmark_data(file_path):
    """Fetches URLs from a JSON bookmarks file (Opera, Chrome)."""
    bookmarks = []
    def parse_node(node):
        if node.get('type') == 'url':
            try:
                timestamp = (int(node['date_added']) / 1000000) - 11644473600
                bookmarks.append((timestamp, node['url'], 1))
            except (ValueError, KeyError): pass
        elif node.get('type') == 'folder' and 'children' in node:
            for child in node['children']: parse_node(child)
    with open(file_path, 'r', encoding='utf-8') as f: data = json.load(f)
    for root_name, root_node in data.get('roots', {}).items(): parse_node(root_node)
    bookmarks.sort(key=lambda x: x[0])
    return bookmarks

def map_data_to_midi(history_data, bpm, key, octave_range, voice_ranges, euclidean_params, time_constraint, step_constraint):
    """Maps browsing history data to a 4-voice MIDI sequence with musical constraints."""
    num_voices = 4
    midi_file = MIDIFile(num_voices, removeDuplicates=False)
    
    scale_notes = []
    if key:
        root, scale = key.split('-')
        scale_notes = get_scale_notes(root, scale)
        print(f"Constraining notes to the key of {root.capitalize()} {scale.replace('_', ' ')}.")

    for i in range(num_voices):
        midi_file.addTrackName(i, 0, f"Voice {i+1}")
        midi_file.addTempo(i, 0, bpm)

    if not history_data:
        print("No data to process. MIDI file will be empty.")
        return midi_file

    last_time = history_data[0][0]
    visit_counts = [item[2] for item in history_data]
    max_visit_count = max(visit_counts) if visit_counts else 1
    if max_visit_count == 0: max_visit_count = 1
    last_note_added = {}
    voice_beat_cursors = {i: 0 for i in range(num_voices)}
    euclidean_patterns = {}
    if euclidean_params:
        steps, pulses_list = euclidean_params
        for i in range(num_voices):
            euclidean_patterns[i] = generate_euclidean_rhythm(steps, pulses_list[i])
        print(f"Using Euclidean Rhythms with {steps} steps.")
        for i in range(num_voices):
            print(f"  Voice {i+1} (pulses: {pulses_list[i]}): {euclidean_patterns[i]}")

    # Apply step constraint by slicing the input data
    if step_constraint:
        history_data = history_data[:step_constraint]
        print(f"Constraining output to {step_constraint} steps.")

    for timestamp, url, visit_count in history_data:
        try:
            parsed_url = urlparse(url)
            domain = parsed_url.netloc
            path = parsed_url.path
        except Exception:
            continue

        voice_index = hash(domain) % num_voices
        current_voice_range = voice_ranges[voice_index] if voice_ranges else octave_range
        note_range_size = current_voice_range[1] - current_voice_range[0]
        base_note = current_voice_range[0] + (abs(hash(domain)) % (note_range_size // 2))
        path_shift = len(path) % 12
        pitch = base_note + path_shift
        if scale_notes: pitch = snap_to_scale(pitch, scale_notes)
        pitch = max(current_voice_range[0], min(current_voice_range[1], pitch))
        normalized_visits = visit_count / max_visit_count
        velocity = int(VELOCITY_BASE + (normalized_visits * VELOCITY_MODULATION))
        velocity = max(0, min(127, velocity))

        if euclidean_params:
            beats_per_second = bpm / 60.0
            steps_per_beat = euclidean_params[0] / 4.0
            duration = 1.0 / steps_per_beat
            pattern = euclidean_patterns[voice_index]
            cursor = voice_beat_cursors[voice_index]
            while True:
                if pattern[cursor % len(pattern)] == 1:
                    start_time_beats = cursor / steps_per_beat
                    # Apply time constraint
                    if time_constraint and (start_time_beats / beats_per_second) > time_constraint:
                        return midi_file # End processing
                    voice_beat_cursors[voice_index] = cursor + 1
                    break
                cursor += 1
            start_time = start_time_beats
        else:
            time_delta = timestamp - last_time
            start_time = timestamp - history_data[0][0]
            # Apply time constraint
            if time_constraint and start_time > time_constraint:
                return midi_file # End processing
            duration = max(0.25, min(4.0, time_delta / 2.5))
            last_time = timestamp

        current_note_key = (pitch, start_time)
        if last_note_added.get(voice_index) == current_note_key:
            continue

        midi_file.addNote(voice_index, 0, pitch, start_time, duration, velocity)
        last_note_added[voice_index] = current_note_key

    return midi_file

def parse_range(range_str):
    try:
        low, high = map(int, range_str.split('-'))
        return (low, high)
    except:
        raise argparse.ArgumentTypeError(f"Invalid range format: '{range_str}'. Use 'min-max'.")

def parse_time(time_str):
    """Parses a time string like MM:SS.F into total seconds."""
    match = re.match(r'(\d+):(\d{2}(\.\d+)?)', time_str)
    if not match:
        raise argparse.ArgumentTypeError(f"Invalid time format: '{time_str}'. Use 'MM:SS.F'.")
    minutes = int(match.group(1))
    seconds = float(match.group(2))
    return (minutes * 60) + seconds

def main():
    parser = argparse.ArgumentParser(
        description="Convert browser history or bookmarks into a polyphonic MIDI sequence.",
        formatter_class=argparse.RawTextHelpFormatter
    )
    # General arguments
    parser.add_argument('--browser', required=True, choices=['chrome', 'firefox', 'opera', 'operagx'], help="Specify the browser type.")
    parser.add_argument('--data-file', type=str, help="Specify a direct path to the browser history or bookmarks file.\nOverrides automatic path detection.")
    parser.add_argument('--bpm', type=int, default=DEFAULT_BPM, help=f"Set the tempo in BPM. Default is {DEFAULT_BPM}.")
    
    # Constraint arguments
    constraint_group = parser.add_mutually_exclusive_group()
    constraint_group.add_argument('--constrain-time', type=parse_time, help="Set a maximum duration for the piece (e.g., '05:30.5').")
    constraint_group.add_argument('--steps', type=int, help="Limit the number of musical events (notes) to process.")

    # Music Theory arguments
    parser.add_argument('--key', type=str, help="Set the musical key (e.g., 'C-major', 'A-natural_minor').\nAvailable scales: " + ", ".join(MUSIC_THEORY.keys()))
    parser.add_argument('--octave-range', type=parse_range, default="36-96", help="Global MIDI note range (0-127). Default is 36-96.")
    parser.add_argument('--voice-ranges', type=str, help="Per-voice MIDI note ranges, comma-separated. Overrides --octave-range.\nExample: '36-48,48-60,60-72,72-84'")
    
    # Euclidean Rhythm arguments
    parser.add_argument('--use-euclidean', action='store_true', help="Enable Euclidean rhythm mode.")
    parser.add_argument('--euclidean-steps', type=int, default=16, help="Total steps in the Euclidean cycle (default: 16).")
    parser.add_argument('--euclidean-pulses', type=str, help="Comma-separated list of pulses for each of the 4 voices.\nExample: '5,3,7,4'")
    args = parser.parse_args()

    voice_ranges = None
    if args.voice_ranges:
        try:
            voice_ranges = [parse_range(r.strip()) for r in args.voice_ranges.split(',')]
            if len(voice_ranges) != 4: raise ValueError("You must provide exactly 4 ranges.")
            print(f"Using per-voice ranges: {voice_ranges}")
        except (ValueError, argparse.ArgumentTypeError) as e: parser.error(str(e))

    euclidean_params = None
    if args.use_euclidean:
        if not args.euclidean_pulses: parser.error("--euclidean-pulses is required when --use-euclidean is set.")
        try:
            pulses = [int(p.strip()) for p in args.euclidean_pulses.split(',')]
            if len(pulses) != 4: raise ValueError("You must provide exactly 4 pulse counts.")
            euclidean_params = (args.euclidean_steps, pulses)
        except (ValueError, argparse.ArgumentTypeError) as e: parser.error(f"Invalid format for --euclidean-pulses. {e}")

    if args.constrain_time:
        print(f"Constraining output to a maximum of {args.constrain_time} seconds.")

    print(f"Starting process for {args.browser} at {args.bpm} BPM...")

    try:
        if args.data_file:
            data_file_path = args.data_file
            if not os.path.exists(data_file_path): raise FileNotFoundError(f"Specified data file not found: {data_file_path}")
            print(f"Using specified data file: {data_file_path}")
        else:
            print("Locating browser data file automatically...")
            data_file_path = get_data_file_path(args.browser)
        
        print(f"Found data file at: {data_file_path}")
        
        if args.browser in ['opera', 'operagx']:
            print("Fetching bookmark data (JSON)...")
            source_data = fetch_bookmark_data(data_file_path)
        else:
            print("Fetching history data (SQLite)...")
            source_data = fetch_history_data(data_file_path, args.browser)
            
        print(f"Found {len(source_data)} entries.")
        print("Composing MIDI sequence...")
        midi_sequence = map_data_to_midi(source_data, args.bpm, args.key, args.octave_range, voice_ranges, euclidean_params, args.constrain_time, args.steps)
        with open(OUTPUT_FILENAME, "wb") as output_file:
            midi_sequence.writeFile(output_file)
        print("\n----------------------------------------------------")
        print(f"Success! MIDI file created: {OUTPUT_FILENAME}")
        print("----------------------------------------------------")

    except (ValueError, FileNotFoundError, NotImplementedError) as e:
        print(f"\nError: {e}")
    except Exception as e:
        print(f"\nAn unexpected error occurred: {e}")
        print("--- Full Traceback ---")
        traceback.print_exc()
        print("----------------------")

if __name__ == '__main__':
    main()

