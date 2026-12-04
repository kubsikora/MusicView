"""Odtwarza plik WAV na wskazane urządzenie WASAPI (np. CABLE Input) — symuluje Spotify."""
import sys, wave, pyaudiowpatch as p
path, needle = sys.argv[1], sys.argv[2].lower()
a = p.PyAudio(); api = a.get_host_api_info_by_type(p.paWASAPI)['index']
dev = next(d for d in (a.get_device_info_by_index(i) for i in range(a.get_device_count()))
           if d['hostApi'] == api and d['maxOutputChannels'] > 0 and needle in d['name'].lower())
w = wave.open(path)
s = a.open(format=p.paInt16, channels=w.getnchannels(), rate=w.getframerate(), output=True, output_device_index=dev['index'])
while (b := w.readframes(1024)):
    s.write(b)
s.stop_stream(); s.close(); a.terminate()
