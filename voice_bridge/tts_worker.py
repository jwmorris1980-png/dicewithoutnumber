import asyncio
import base64
import json
import sys

import edge_tts


async def main():
    for line in sys.stdin:
        request = json.loads(line)
        try:
            communicate = edge_tts.Communicate(request["text"], request["voice"])
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    print(json.dumps({
                        "type": "audio", "id": request["id"],
                        "data": base64.b64encode(chunk["data"]).decode("ascii"),
                    }), flush=True)
            result = {"type": "done", "ok": True, "id": request["id"]}
        except Exception as error:
            result = {"type": "error", "error": str(error), "id": request.get("id")}
        print(json.dumps(result), flush=True)


asyncio.run(main())
