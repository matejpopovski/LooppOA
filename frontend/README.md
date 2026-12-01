# Frontend

Next.js 16 static export. See the [root README](../README.md) for architecture.

```bash
npm ci
NEXT_PUBLIC_API_BASE=http://localhost:8000 npm run dev   # UI on :3000, API on :8000
npm run build                                           # static files in out/ (served by the API)
```

- `hooks/useAgent.ts`: session, SSE stream parsing, interruption
- `hooks/useVoice.ts`: Web Speech STT, endpointing, sentence-chunked TTS, echo-guarded barge-in
- `components/`: chat bubbles + live step timeline, voice panel with waveform, observability drawer, sidebar
