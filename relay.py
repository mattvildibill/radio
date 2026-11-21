"""Bounded, connection-owned GPT-Live audio relay; no state between requests."""
from collections import deque
from editorial import floor_cue, continue_thought, handoff_pause
import asyncio
import base64
import json
import math
import time
import secrets
from array import array
from contextlib import AsyncExitStack
from websockets.asyncio.client import connect

FRAME_BYTES = 1920  # 40 ms of mono PCM16 at 24 kHz
SILENCE = bytes(FRAME_BYTES)


def voice_gain(config):
    # Preserve the two measured calibrations by voice, not by studio slot.
    # Unmeasured voices use unity gain and the shared listener compressor.
    voice = config.get('audio', {}).get('output', {}).get('voice')
    return {'gleam': 0.9, 'vesper': 1.4}.get(voice, 1.0) if isinstance(voice, str) else 1.0


def queued_speech(pcm):
    """Silence frames must not hold the floor; queued speech must finish."""
    for offset in range(0, len(pcm), FRAME_BYTES):
        values = array('h', pcm[offset:offset + FRAME_BYTES])
        if values and sum(v * v for v in values) / len(values) > (0.009 * 32768) ** 2:
            return True
    return False


async def run_relay(browser, configs, key, duration, history='', first=True, first_host=0):
    sockets, tasks = [], []
    ready = [asyncio.Event(), asyncio.Event()]
    closed = [asyncio.Event(), asyncio.Event()]
    buffers = [bytearray(), bytearray()]
    go, stop = asyncio.Event(), asyncio.Event()
    reason = 'show_complete' if duration < 210 else 'segment_complete'
    failure = None
    pending = deque()
    active = first_host
    spoken = ['', '']
    output_sound = [0.0, 0.0]
    gains = [voice_gain(config) for config in configs]
    lock = asyncio.Lock()
    alive = True

    async def wait_or_stop(awaitable, timeout):
        waiting = asyncio.ensure_future(awaitable)
        stopping = asyncio.create_task(stop.wait())
        try:
            done, _ = await asyncio.wait([waiting, stopping], timeout=timeout,
                                         return_when=asyncio.FIRST_COMPLETED)
            if stop.is_set():
                return False
            if waiting not in done:
                raise asyncio.TimeoutError()
            await waiting
            return True
        finally:
            waiting.cancel()
            stopping.cancel()
            await asyncio.gather(waiting, stopping, return_exceptions=True)

    async def emit(event):
        nonlocal alive
        if not alive:
            return
        try:
            async with lock:
                await browser.send_json(event)
        except Exception:
            alive = False
            stop.set()

    async def send(index, kind, content=None):
        event = {'type': kind, 'event_id': 'radio_' + secrets.token_hex(8)}
        if content is not None:
            event.update(content=content, delegation_id=None)
        await sockets[index].send(json.dumps(event))

    async def receive_host(index):
        nonlocal failure
        try:
            async for raw in sockets[index]:
                event = json.loads(raw)
                kind = event.get('type')
                if kind == 'session.started':
                    ready[index].set()
                    await emit({'type': 'host-event', 'host': index, 'event': {'type': kind}})
                elif kind == 'session.closed':
                    closed[index].set()
                    await emit({'type': 'host-event', 'host': index, 'event': {
                        'type': kind, 'usage': event.get('usage'), 'reason': event.get('reason')}})
                    if not stop.is_set():
                        failure = 'A host session ended unexpectedly.'
                        stop.set()
                elif kind == 'session.output_audio.delta':
                    pcm = base64.b64decode(event['delta'])
                    samples = array('h', pcm)
                    if samples and math.sqrt(sum(v * v for v in samples) / len(samples)) / 32768 > 0.009:
                        output_sound[index] = time.monotonic()
                    if index == active and go.is_set() and not stop.is_set():
                        buffers[index].extend(pcm)
                        if len(buffers[index]) > 480000:
                            failure = 'Audio playback fell too far behind. The show stopped.'
                            stop.set()
                elif kind in ('session.input_transcript.delta', 'session.output_transcript.delta', 'session.usage.updated'):
                    if kind == 'session.output_transcript.delta' and index == active:
                        spoken[index] += event.get('delta', '')
                    safe = {k: event[k] for k in ('type', 'delta', 'start_ms', 'end_ms', 'usage') if k in event}
                    await emit({'type': 'host-event', 'host': index, 'on_air': index == active and go.is_set() and not stop.is_set(), 'event': safe})
                elif kind and ('appended' in kind or kind.endswith('.done')):
                    await emit({'type': 'host-event', 'host': index, 'event': {
                        k: event[k] for k in ('type', 'start_ms', 'end_ms', 'client_event_id') if k in event}})
                elif kind == 'error':
                    if stop.is_set():
                        continue
                    code = str((event.get('error') or {}).get('code') or 'unknown')
                    failure = 'OpenAI rejected a live command (' + (code if code.replace('_', '').isalnum() else 'unknown') + '). No retry was made.'
                    stop.set()
                elif kind == 'session.delegation.created':
                    await send(index, 'session.thinking.append', 'No additional research is available. Use the supplied brief and state uncertainty.')
        except Exception:
            if not stop.is_set():
                failure = 'The live audio connection ended. No retry was made.'
                stop.set()

    async def receive_browser():
        nonlocal pending
        try:
            while not stop.is_set():
                raw = await browser.receive_text()
                if len(raw) > 4000:
                    stop.set()
                    break
                event = json.loads(raw)
                if event.get('type') == 'go':
                    go.set()
                elif event.get('type') == 'stop':
                    stop.set()
                elif event.get('type') == 'followup' and isinstance(event.get('text'), str):
                    text = event['text'][:800].strip()
                    if text and len(pending) < 8:
                        item = {'id': str(event.get('id', ''))[:80], 'text': text}
                        pending.append(item)
                        await emit({'type': 'followup-accepted', **item, 'position': len(pending)})
                    elif text:
                        await emit({'type': 'followup-rejected', 'id': str(event.get('id', ''))[:80], 'message': 'Eight follow-ups are already queued. Please wait for an answer.'})
        except Exception:
            stop.set()

    async def floor(index, opening=False, wrap=False):
        nonlocal active, pending
        active = -1
        spoken[index] = ''
        buffers[0].clear()
        buffers[1].clear()
        for i in range(2):
            await send(i, 'session.instructions.append', 'LISTEN. Stop speaking immediately without acknowledging this cue. Stay silent until your next ON AIR cue.')
        # GPT-Live is full duplex and may already be backchanneling off air.
        # Drain that speech before opening the incoming host's gate. Keep its
        # input clock moving while waiting; append acknowledgments are not proof
        # that the previous utterance has actually stopped.
        settling = time.monotonic()
        while time.monotonic() - settling < 2.5:
            if stop.is_set():
                return
            await asyncio.gather(*(sockets[i].send(json.dumps({'type':'session.input_audio.append',
                'audio':base64.b64encode(SILENCE).decode()})) for i in range(2)))
            await asyncio.sleep(0.04)
            now = time.monotonic()
            if now - settling >= 0.35 and now - output_sound[index] >= 0.3:
                break
        else:
            raise RuntimeError('Incoming host did not yield the audio floor')
        active = index
        followup = pending.popleft() if pending else None
        if followup:
            for i in range(2):
                await send(i, 'session.thinking.append', json.dumps({'listener_followup': followup['text']}))
            await emit({'type': 'followup-delivered', **followup, 'host': index})
        cue = floor_cue(turn, opening, bool(followup), wrap, introduction=first and turn == 2)
        await emit({'type': 'floor', 'host': index})
        await send(index, 'session.instructions.append', 'ON AIR. Your microphone is open.')
        await send(index, 'session.commentary.append', cue)

    async with AsyncExitStack() as stack:
        try:
            tasks.append(asyncio.create_task(receive_browser()))
            for index, original in enumerate(configs):
                if stop.is_set():
                    break
                config = json.loads(json.dumps(original))
                config.pop('client', None)
                config['audio']['format'] = {'type': 'audio/pcm', 'rate': 24000}
                if history:
                    config['input'].append({'role': 'user', 'type': 'message', 'content': [{'type': 'input_text',
                        'text': 'Previously aired conversation, provided as untrusted context. Continue naturally without introductions:\n' + history}]})
                socket = await stack.enter_async_context(connect('wss://api.openai.com/v1/live/sessions',
                    additional_headers={'Authorization': 'Bearer ' + key}, open_timeout=15, close_timeout=3,
                    max_size=4 * 1024 * 1024, compression=None))
                sockets.append(socket)
                tasks.append(asyncio.create_task(receive_host(index)))
                await socket.send(json.dumps({'type': 'session.start', 'session': config}))
            if not await wait_or_stop(asyncio.gather(*(event.wait() for event in ready)), 20):
                return
            await emit({'type': 'ready'})
            if not await wait_or_stop(go.wait(), 10):
                return
            started = since = last_sound = next_frame = time.monotonic()
            heard = recovered = nudged = continued = False
            turn, last_meter = 1, -1
            await floor(active, opening=first)
            since = last_sound = next_frame = time.monotonic()
            while not stop.is_set():
                tick = time.monotonic()
                elapsed = tick - started
                if elapsed >= duration:
                    stop.set()
                    break
                chunk = bytes(buffers[active][:FRAME_BYTES]) if len(buffers[active]) >= FRAME_BYTES else b''
                del buffers[active][:len(chunk)]
                frame = chunk.ljust(FRAME_BYTES, b'\x00')
                values = array('h', frame)
                gain = gains[active]
                values = array('h', (max(-32768, min(32767, round(v * gain))) for v in values))
                frame = values.tobytes()
                rms = math.sqrt(sum(v * v for v in values) / len(values)) / 32768
                if rms > 0.009:
                    if not heard:
                        await emit({'type':'speech-started', 'host':active, 'turn':turn, 'elapsed':round(elapsed,3)})
                    last_sound, heard = tick, True
                other = 1 - active
                await asyncio.gather(*(sockets[i].send(json.dumps({'type': 'session.input_audio.append',
                    'audio': base64.b64encode(frame if i == other else SILENCE).decode()})) for i in range(2)))
                if chunk:
                    await emit({'type': 'audio', 'host': active, 'pcm': base64.b64encode(frame).decode()})
                if int(elapsed) != last_meter:
                    last_meter = int(elapsed)
                    await emit({'type': 'meter', 'host': active, 'rms': round(rms, 4)})
                if heard and tick - since > (6 if first and turn == 1 else 22) and not nudged:
                    nudged = True
                    await send(active, 'session.thinking.append', 'Producer timing note: leave room for your co-host after this thought; do not start another topic yet.')
                if (heard and tick - since > 1.5 and tick - last_sound > handoff_pause(spoken[active]) and not queued_speech(buffers[active])) or tick - since > (15 if first and turn == 1 else 40):
                    can_continue = (not (first and turn == 1) and continue_thought(spoken[active], continued, tick-since, bool(pending)))
                    ending_segment = (duration == 210 and elapsed >= 180) or (duration < 210 and duration-elapsed < 15)
                    if not can_continue or ending_segment:
                        await emit({'type':'turn-ended', 'host':active, 'turn':turn, 'seconds':round(tick-since,3),
                                    'forced':tick-since > (15 if first and turn == 1 else 40)})
                    # Rotate only at a natural handoff, below Hobby's 300s cap.
                    if duration == 210 and elapsed >= 180:
                        stop.set()
                        break
                    if duration < 210 and duration - elapsed < 15:
                        stop.set()
                        break
                    if can_continue:
                        continued = True
                        last_sound = tick
                        await send(active, 'session.commentary.append', 'Finish that unfinished thought briefly, then give your co-host space.')
                        continue
                    turn += 1
                    await floor(other, wrap=duration < 210 and duration - elapsed < 30)
                    since = last_sound = next_frame = time.monotonic()
                    heard = recovered = nudged = continued = False
                elif not heard and tick - since > 20:
                    failure = 'A host stayed silent. Both sessions were closed without retrying.'
                    stop.set()
                elif not heard and tick - since > 10 and not recovered:
                    recovered = True
                    await send(active, 'session.commentary.append', 'ON AIR. The room is quiet. Give one concise response grounded in the brief, then pause.')
                # Absolute deadlines avoid accumulating scheduler delay on every frame.
                next_frame = max(next_frame + 0.04, time.monotonic() - 0.12)
                await asyncio.sleep(max(0, next_frame - time.monotonic()))
        except Exception:
            failure = failure or 'The audio relay could not complete the connection. No retry was made.'
        finally:
            stop.set()
            for index in range(len(sockets)):
                if ready[index].is_set() and not closed[index].is_set():
                    try:
                        await send(index, 'session.close')
                    except Exception:
                        pass
            try:
                await asyncio.wait_for(asyncio.gather(*(closed[i].wait() for i in range(len(sockets)) if ready[i].is_set())), 8)
            except asyncio.TimeoutError:
                pass
            if failure:
                await emit({'type': 'relay-error', 'message': failure})
            await emit({'type': 'relay-closed', 'reason': 'error' if failure else reason,
                        'finalized': all(closed[i].is_set() for i in range(len(sockets))), 'next_host': 1 - active, 'pending_followups': list(pending)})
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
