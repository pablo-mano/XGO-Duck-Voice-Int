"""Same-origin voice controls; all writes run in the voice process."""
import asyncio
import json
from urllib.parse import urlsplit
from fastapi import Request
from fastapi.responses import JSONResponse
from live_voice import validate_personality


def register_voice_region(ui, voice, config):
    def read():
        try:
            return config.region_status()
        except ValueError as exc:
            return JSONResponse({'error': str(exc)}, status_code=409)

    async def submit(request: Request, path, *, read_only=False):
        origin = request.headers.get('origin')
        if request.headers.get('x-device-test') != '1' or (
                origin and urlsplit(origin).netloc != request.headers.get('host')):
            return JSONResponse({'error': 'Request origin mismatch.'}, status_code=403)
        if read_only:
            try:
                profile = await asyncio.to_thread(voice.call, path)
                return JSONResponse(profile, headers={"Cache-Control": "no-store"})
            except (ValueError, OSError):
                return JSONResponse({'error': 'Voice settings unavailable.'}, status_code=503)
        personality = path == '/live/personality'
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > (8192 if personality else 1024):
                return JSONResponse({'error': 'Request body too large.'}, status_code=413)
        try:
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError()
            if personality:
                body = validate_personality(body)
            elif path.startswith('/live/'):
                if set(body) != {'enabled'} or type(body['enabled']) is not bool:
                    raise ValueError()
            elif path == '/provider':
                if set(body) != {'provider'} or body['provider'] not in ('cn', 'global', 'live'):
                    raise ValueError()
            elif set(body) != {'cloud_region'} or body['cloud_region'] not in ('cn', 'global'):
                raise ValueError()
        except (ValueError, TypeError, UnicodeDecodeError):
            if personality:
                return JSONResponse({'error': 'Invalid voice or prompt.'}, status_code=400)
            error = 'Expected a boolean enabled flag.' if path.startswith('/live/') else 'Select cn or global.'
            return JSONResponse({'error': error}, status_code=400)
        try:
            return await asyncio.to_thread(voice.call, path, body)
        except ValueError as exc:
            return JSONResponse({'error': str(exc)}, status_code=400)
        except OSError:
            return JSONResponse({'error': 'Voice service unavailable. Please retry.'}, status_code=503)

    async def write(request: Request):
        return await submit(request, '/region')

    async def set_provider(request: Request):
        return await submit(request, '/provider')

    async def set_live_enabled(request: Request):
        return await submit(request, '/live/enabled')

    async def set_live_motion(request: Request):
        return await submit(request, '/live/motion')

    async def set_live_travel(request: Request):
        return await submit(request, '/live/travel')

    async def get_personality(request: Request):
        return await submit(request, '/live/personality', read_only=True)

    async def set_personality(request: Request):
        return await submit(request, '/live/personality')

    ui.expose_api('GET', '/api/voice/live/personality', get_personality)
    ui.expose_api('POST', '/api/voice/live/personality', set_personality)
    ui.expose_api('POST', '/api/voice/provider', set_provider)
    ui.expose_api('POST', '/api/voice/live/motion', set_live_motion)
    ui.expose_api('POST', '/api/voice/live/travel', set_live_travel)
    ui.expose_api('POST', '/api/voice/live/enabled', set_live_enabled)
    ui.expose_api('GET', '/api/voice/region', read)
    ui.expose_api('POST', '/api/voice/region', write)
