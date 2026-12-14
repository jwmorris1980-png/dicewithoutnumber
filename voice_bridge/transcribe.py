import base64
import io
import json
import os
import sys
import wave
import audioop

try:
    from groq import Groq
except ImportError:
    Groq = None

model = None
groq_client = Groq(api_key=os.getenv("GROQ_API_KEY")) if Groq and os.getenv("GROQ_API_KEY") else None

def get_local_model():
    global model
    if model is None:
        from faster_whisper import WhisperModel
        model = WhisperModel("tiny.en", device="cpu", compute_type="int8", cpu_threads=2)
    return model

def transcribe(path):
    segments, _ = get_local_model().transcribe(path, language="en", beam_size=1, vad_filter=True)
    return " ".join(s.text.strip() for s in segments).strip()

def transcribe_pcm(encoded):
    pcm = base64.b64decode(encoded)
    if len(pcm) < 4:
        return ""
    mono_48k = audioop.tomono(pcm, 2, 0.5, 0.5)
    mono_16k, _ = audioop.ratecv(mono_48k, 2, 1, 48000, 16000, None)
    if groq_client is not None:
        wav_buffer = io.BytesIO()
        with wave.open(wav_buffer, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(16000)
            wav_file.writeframes(mono_16k)
        wav_buffer.seek(0)
        result = groq_client.audio.transcriptions.create(
            file=("speech.wav", wav_buffer.read()),
            model="whisper-large-v3-turbo", language="en",
            response_format="json", temperature=0.0,
        )
        return result.text.strip()
    segments, _ = get_local_model().transcribe(
        io.BytesIO(mono_16k), language="en", beam_size=1, vad_filter=False,
        condition_on_previous_text=False, without_timestamps=True,
    )
    return " ".join(s.text.strip() for s in segments).strip()

if len(sys.argv) > 1:
    print(transcribe(sys.argv[1]))
else:
    # Persistent worker mode: one file path in, one JSON result out. Keeping the
    # model loaded avoids a costly startup for every spoken turn.
    for line in sys.stdin:
        path = line.strip()
        if not path:
            continue
        try:
            request = json.loads(path)
            result = {"text": transcribe_pcm(request["pcm"])} if "pcm" in request else {"text": transcribe(request["path"])}
        except Exception as error:
            result = {"error": str(error)}
        print(json.dumps(result), flush=True)
