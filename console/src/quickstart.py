import json
import os
import time
import uuid
from websockets.sync.client import connect

url = "ws://localhost:8145/v1/realtime?model=cascade-local"
key = os.environ["OMNIDUPLEX_API_KEY"]
headers = {"Authorization": "Bearer " + key}

with connect(url, additional_headers=headers) as ws:
    def send(kind, **fields):
        ws.send(json.dumps({"type": kind, **fields}))

    send("session.update", session={
        "model": "cascade-local", "modalities": ["text"],
        "turn_detection": None, "extra_body": {"auto_response": False}
    })
    deadline = time.monotonic() + 60
    sent = False
    reply = ""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("等待回复超时")
        event = json.loads(ws.recv(timeout=remaining))
        kind = event["type"]
        if kind == "error":
            raise RuntimeError("实时服务返回错误，请检查应用配置")
        if not sent and kind in ("session.created", "session.updated"):
            send("conversation.item.create", item={
                "id": "item_" + uuid.uuid4().hex,
                "type": "message", "role": "user",
                "content": [{"type": "input_text", "text": "你好，请用一句话介绍自己。"}]
            })
            send("response.create")
            sent = True
        elif kind in ("response.text.delta", "response.output_text.delta"):
            reply += event["delta"]
        elif kind == "response.done":
            if event["response"]["status"] != "completed" or not reply:
                raise RuntimeError("未获得完整的文本回复")
            print(reply)
            break
