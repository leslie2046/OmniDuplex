import json
import os
import time
import uuid
from websockets.sync.client import connect

url = "ws://localhost:8145/v1/realtime?model=cascade&protocol=od-v2"
key = os.environ["OMNIDUPLEX_API_KEY"]
headers = {"Authorization": "Bearer " + key}

with connect(url, additional_headers=headers) as ws:
    def send(kind, **fields):
        ws.send(json.dumps({"type": kind, **fields}))

    deadline = time.monotonic() + 60

    def receive():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("等待回复超时")
        event = json.loads(ws.recv(timeout=remaining))
        if event["type"] == "error":
            raise RuntimeError("实时服务返回错误，请检查应用配置")
        return event

    send("session.update", session={
        "type": "realtime", "model": "cascade",
        "output_modalities": ["text"],
        "turn_detection": None, "extra_body": {"auto_response": False}
    })
    while True:
        event = receive()
        if event["type"] == "session.updated":
            if event["session"]["output_modalities"] != ["text"]:
                raise RuntimeError("服务端未确认仅文本输出")
            break

    item_id = "item_" + uuid.uuid4().hex
    send("conversation.item.create", item={
        "id": item_id, "type": "message", "role": "user",
        "content": [{"type": "input_text", "text": "你好，请用一句话介绍自己。"}]
    })
    while True:
        event = receive()
        if event["type"] == "conversation.item.added" and event["item"]["id"] == item_id:
            break
    send("response.create")

    response_id = None
    reply = ""
    while True:
        event = receive()
        kind = event["type"]
        if kind == "response.created":
            response_id = event["response"]["id"]
        elif kind == "response.output_text.delta" and event["response_id"] == response_id:
            reply += event["delta"]
        elif kind == "response.done" and event["response"]["id"] == response_id:
            if event["response"]["status"] != "completed" or not reply:
                raise RuntimeError("未获得完整的文本回复")
            print(reply)
            break

    send("session.close")
    while receive()["type"] != "session.closed":
        pass
