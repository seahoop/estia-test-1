import { useState, useEffect, useRef, useCallback } from 'react';

const AUDIO_SRC   = '/audio/estia-startup.mp3';
const STORAGE_KEY = 'estiaAudioEnabled';
const VOLUME      = 0.65;

// audioStatus values: 'checking' | 'ready' | 'blocked' | 'missing'

async function attemptPlay(audio) {
  // audio.play() returns a Promise in modern browsers but undefined in some
  // test environments (jsdom) and very old browsers. Guard both cases.
  const result = audio.play();
  if (result !== undefined && typeof result.then === 'function') {
    await result;
  }
}

export function useStartupAudio() {
  const [audioStatus, setAudioStatus] = useState('checking');
  const audioRef     = useRef(null);
  const attemptedRef = useRef(false);

  const createAudio = useCallback(() => {
    if (audioRef.current) return audioRef.current;
    const a = new Audio(AUDIO_SRC);
    a.volume = VOLUME;
    audioRef.current = a;
    return a;
  }, []);

  // Manual play — called when user clicks the "AUDIO BLOCKED" button
  const play = useCallback(async () => {
    if (audioStatus === 'missing') return;
    const audio = createAudio();
    try {
      audio.currentTime = 0;
      await attemptPlay(audio);
      setAudioStatus('ready');
      localStorage.setItem(STORAGE_KEY, 'true');
    } catch {
      setAudioStatus('blocked');
    }
  }, [audioStatus, createAudio]);

  // Autoplay attempt on mount
  useEffect(() => {
    if (attemptedRef.current) return;
    attemptedRef.current = true;

    async function tryAutoplay() {
      // Probe for the file before wasting time on a play attempt
      try {
        const res = await fetch(AUDIO_SRC, { method: 'HEAD' });
        if (!res.ok) {
          setAudioStatus('missing');
          return;
        }
      } catch {
        // fetch failed (offline / test mock) — still attempt play below
      }

      const audio = createAudio();
      try {
        await attemptPlay(audio);
        setAudioStatus('ready');
        localStorage.setItem(STORAGE_KEY, 'true');
      } catch {
        setAudioStatus('blocked');
      }
    }

    tryAutoplay();
  }, [createAudio]);

  return { audioStatus, play };
}
