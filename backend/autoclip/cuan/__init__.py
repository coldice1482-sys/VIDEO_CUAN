"""VIDEO_CUAN extensions on top of AutoClip.

What upstream AutoClip does not have, and this package adds:

- ``modes``     one switch between offline (Ollama + Piper) and online (Gemini/Claude +
                Google Cloud TTS).
- ``rights``    a permission record per source: which creator, what they allowed,
                proof. Export is refused without one.
- ``tts``       Indonesian text-to-speech, Piper (offline) or Google Cloud (online).
- ``narration`` an Indonesian commentary script written by the LLM, voiced and mixed
                over a clip with the original audio ducked underneath.
- ``longform``  stitch several clips into a 16:9 video with narrated intro, bridges
                and outro, plus chapter timestamps.
- ``policy``    a pre-upload check against YouTube's reused/inauthentic content rules.
- ``metadata``  a draft title, description (with credit and chapters) and tags.
"""
