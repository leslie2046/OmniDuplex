"""Private tool execution service for OmniDuplex. No caller-selected URLs."""
import ast
import asyncio
import datetime as dt
import hmac
import json
import math
import operator
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.client.sse import sse_client
from pydantic import BaseModel, Field
from jsonschema import validate

app = FastAPI()
TOKEN = os.getenv("TOOL_GATEWAY_TOKEN", "")
CONFIG = Path(os.getenv("MCP_CONFIG", "/config/mcp.json"))
MAX_TOOLS = 32
MAX_OUTPUT = 12000
LIMIT = asyncio.Semaphore(4)

def spec(name, description, properties=None, required=None):
    return {"type":"function","name":name,"description":description,"parameters":{
        "type":"object","properties":properties or {},"required":required or [],"additionalProperties":False}}

BUILTINS = [
    spec("calculator","精确计算数学表达式；支持加减乘除、括号和有限次幂。",{"expression":{"type":"string","maxLength":200}},["expression"]),
    spec("current_datetime","获取服务器配置时区的当前日期、时间和星期。"),
]
OPS = {ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,ast.Div:operator.truediv,ast.Mod:operator.mod,ast.Pow:operator.pow}
def calculate(expression):
    root=ast.parse(expression, mode="eval")
    if len(list(ast.walk(root)))>64: raise ValueError("expression too complex")
    def walk(n):
        if isinstance(n,ast.Constant) and type(n.value) in (int,float): v=n.value
        elif isinstance(n,ast.UnaryOp) and type(n.op) in (ast.USub,ast.UAdd):
            v=walk(n.operand)*(-1 if isinstance(n.op,ast.USub) else 1)
        elif isinstance(n,ast.BinOp) and type(n.op) in OPS:
            a,b=walk(n.left),walk(n.right)
            if isinstance(n.op,ast.Pow) and (abs(b)>100 or (a<0 and b%1)): raise ValueError("unsupported exponent")
            v=OPS[type(n.op)](a,b)
        else: raise ValueError("unsupported expression")
        if type(v) not in (int,float) or abs(v)>1e100 or not math.isfinite(v): raise ValueError("result out of range")
        return v
    return walk(root.body)

def servers():
    if not CONFIG.is_file(): return {}
    data=json.loads(CONFIG.read_text())
    entries=data.get("mcpServers",{})
    if not isinstance(entries,dict): raise ValueError("mcpServers must be an object")
    # MCP is opt-in and inaccessible unless the operator configures a gateway token.
    return entries if TOKEN else {}

def authorized(request):
    if TOKEN and not hmac.compare_digest(request.headers.get("authorization",""),"Bearer "+TOKEN):
        raise HTTPException(401,"Invalid tool gateway token")

def headers_for(cfg):
    # Header values may contain secrets only via server environment references.
    headers={}
    for key,value in cfg.get("headers",{}).items():
        if not isinstance(value,str): raise ValueError("invalid header")
        if value.startswith("env:"):
            value=os.environ[value[4:]]
        headers[key]=value
    return headers

@asynccontextmanager
async def session_for(cfg):
    url=cfg["url"]
    if not isinstance(url,str) or not url.startswith(("http://","https://")): raise ValueError("invalid MCP URL")
    transport=cfg.get("transport","streamable-http")
    headers=headers_for(cfg)
    if transport=="sse":
        async with sse_client(url,headers=headers) as (read,write):
            async with ClientSession(read,write) as session:
                await session.initialize()
                yield session
    elif transport=="streamable-http":
        async with streamablehttp_client(url,headers=headers) as (read,write,_):
            async with ClientSession(read,write) as session:
                await session.initialize()
                yield session
    else: raise ValueError("unsupported transport")

def tool_name(server, name):
    # Stable, collision-free mapping for names with punctuation.
    import hashlib
    stem=re.sub(r"[^a-zA-Z0-9_]","_",server+"_"+name)[:40]
    return "mcp_"+stem+"_"+hashlib.sha256((server+"\0"+name).encode()).hexdigest()[:10]

async def discover_one(server,cfg):
    allow=cfg.get("allowTools",[])
    if not isinstance(allow,list) or not allow: return []
    async with session_for(cfg) as session:
        items=[];cursor=None
        for _ in range(10):
            result=await session.list_tools(cursor=cursor) if cursor else await session.list_tools()
            items.extend(result.tools);cursor=result.nextCursor
            if not cursor: break
        return [{"type":"function","name":tool_name(server,t.name),"description":(t.description or t.name)[:2000],
                 "parameters":t.inputSchema} for t in items if t.name in allow and t.inputSchema.get("type")=="object"]

@app.get("/api/tools")
async def catalog(request:Request):
    authorized(request)
    items=list(BUILTINS);unavailable=[]
    entries=servers()
    async def one(name,cfg):
        try:
            async with LIMIT:
                return name,await asyncio.wait_for(discover_one(name,cfg),timeout=10)
        except Exception:
            return name,None
    for name,result in await asyncio.gather(*(one(n,c) for n,c in list(entries.items())[:8])):
        if result is None: unavailable.append(name)
        else: items.extend(result)
    return {"tools":items[:MAX_TOOLS],"unavailable":unavailable}

class Call(BaseModel):
    name:str=Field(max_length=64)
    arguments:dict=Field(default_factory=dict)

async def invoke(call):
    for tool in BUILTINS:
        if tool["name"]==call.name:
            validate(call.arguments,tool["parameters"])
            if call.name=="calculator": return {"ok":True,"result":calculate(call.arguments["expression"])}
            now=dt.datetime.now(ZoneInfo(os.getenv("TZ","Asia/Shanghai")))
            return {"ok":True,"datetime":now.isoformat(),"weekday":now.strftime("%A")}
    for server,cfg in servers().items():
        allow=cfg.get("allowTools",[])
        if not isinstance(allow,list): continue
        for original in allow:
            if not isinstance(original,str) or tool_name(server,original)!=call.name: continue
            async with session_for(cfg) as session:
                # Fetch current schema, and validate before executing.
                cursor=None;schema=None
                for _ in range(10):
                    result=await session.list_tools(cursor=cursor) if cursor else await session.list_tools()
                    schema=next((t.inputSchema for t in result.tools if t.name==original),None)
                    if schema is not None or not result.nextCursor: break
                    cursor=result.nextCursor
                if schema is None: raise ValueError("tool no longer available")
                validate(call.arguments,schema)
                result=await session.call_tool(original,arguments=call.arguments)
                data=result.model_dump(mode="json",exclude_none=True)
                # Do not forward image/audio/resource payloads to the language model.
                texts=[x.get("text","") for x in data.get("content",[]) if x.get("type")=="text"]
                structured=data.get("structuredContent")
                output={"ok":not data.get("isError",False),"text":"\n".join(texts),"structured":structured}
                serialized=json.dumps(output,ensure_ascii=False)
                return output if len(serialized)<=MAX_OUTPUT else {"ok":output["ok"],"text":serialized[:MAX_OUTPUT],"truncated":True}
    return {"ok":False,"error":"Unknown or disabled tool"}

@app.post("/api/tools/call")
async def call_tool(call:Call,request:Request):
    authorized(request)
    if len(json.dumps(call.arguments))>16000: raise HTTPException(413,"Arguments too large")
    try:
        async with LIMIT:
            return await asyncio.wait_for(invoke(call),timeout=30)
    except asyncio.TimeoutError: return {"ok":False,"error":"Tool timeout"}
    except Exception: return {"ok":False,"error":"Tool execution failed; check server configuration or arguments"}

@app.get("/health")
async def health(): return {"status":"healthy"}
