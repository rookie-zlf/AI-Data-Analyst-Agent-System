from pathlib import Path
from dotenv import load_dotenv
import shutil
from fastapi import FastAPI,File,UploadFile
from pydantic import BaseModel
from app.agent import create_data_agent
from uuid import uuid4
from app.postgres_store import (create_file_record,delete_file_record,
                                save_agent_turn,save_sql_query_log,create_user,get_user_by_username,user_owns_session)

#langchain官方的消息对象，不用自己手动维护dict消息1队列
from langchain_core.messages import HumanMessage,AIMessage
from app.session_store import save_session,get_session,get_session_ttl,delete_session
import logging

from app.trace_context import (
    current_session_id,current_turn_id
)

from fastapi.responses import JSONResponse
from app.workflow_agent import  build_agent_workflow

import asyncio #实现异步编程
from fastapi.responses import StreamingResponse#流式响应
import json
from fastapi import Depends,HTTPException
from fastapi.security import HTTPBearer,HTTPAuthorizationCredentials
from app.auth import verify_access_token,hash_password,verify_password,create_access_token

load_dotenv()

security = HTTPBearer()#作用是从 HTTP 请求头中提取 Bearer 身份凭证。

def get_current_user(
        #在执行 get_current_user() 之前，先执行 security 依赖，从请求中获取 Bearer Token，再把结果传入 credentials。
        credentials : HTTPAuthorizationCredentials = Depends(security) 
)->str:

    token  = credentials.credentials
    try:
        user_id = verify_access_token(token)
        return user_id
    except ValueError:
        raise HTTPException(status_code=401,
                            detail="Token 无效或已过期",
                            #是 HTTP 身份认证的标准响应头，用来告诉客户端该接口需要 Bearer 身份认证。
                            headers={"www-Authenticate":"Bearer"})



#聊天请求模型
class ChatRequest(BaseModel):
    message :str
    session_id :str

#注册请求模型
class RegisterRequest(BaseModel):
    username : str
    password : str

#登录请求模型
class LoginRequest(BaseModel):
    username : str
    password : str


logger = logging.getLogger(__name__)

agent = create_data_agent()

workflow = build_agent_workflow(agent)

#创建后端应用
app = FastAPI(
    title = "AI Data Analyst Agent System",
    swagger_ui_parameters={
        "swagger_js_url": "https://cdn.staticfile.org/swagger-ui/5.1.0/swagger-ui-bundle.js",
        "swagger_css_url": "https://cdn.staticfile.org/swagger-ui/5.1.0/swagger-ui.css",
    }
              )


UPLOAD_DIR = Path("data/uploads")

UPLOAD_DIR.mkdir(parents=True,exist_ok=True)


@app.get("/")
def root():
    return {
        "message":"AI Data Analyst Agent System is running"
    }


@app.post("/upload")
#需要用户上传一个csv文件
def up_load_csv(
    file : UploadFile = File(...),
   user_id :str = Depends(get_current_user)
):
    filename = Path(file.filename).name
    if not filename.lower().endswith('.csv'):
        return JSONResponse(
            status_code = 400,
            content={
            'success':False,
            'message':'目前只支持CSV文件'
        })

    session_id = str(uuid4())
    #是一个path对象，保存文件的路径，可以通过调用对象方法操作文件
    save_path = UPLOAD_DIR / f'{session_id}_{filename}'

    file_saved = False
    redis_saved = False
    SQL_saved = False

    try:
        with save_path.open('wb') as buffer:
            shutil.copyfileobj(
                 file.file,
                 buffer
                )
        file_saved = True

        session_data = {
            'file_path':str(save_path),
            'messages':[]
         }


        save_session(session_id,session_data)
        redis_saved = True

        create_file_record(session_id,filename,str(save_path),user_id)
        SQL_saved = True

        return {
                "success":True,
                "session_id":session_id,
                "filename":filename,
                "file_path":str(save_path),
                "user_id":user_id
          }
    except Exception as e:
        if redis_saved:
            try:
                delete_session(session_id)
            except Exception as e:
                print(f'回滚redis失败:{str(e)}')
        if file_saved and save_path.exists():
            try:
                save_path.unlink()#删除这个文件
            except Exception as e:
                print(f'回滚文件失败:{str(e)}')
        if SQL_saved:
            try:
                delete_file_record(session_id)
            except Exception as e:
                print(f'回滚sql失败:{str(e)}')

        #它只能在 except 里用，并且会自动把当前异常的 traceback 一起记录下来。
        #用户看简单提示，开发者看详细错误。
        logger.exception(
            '上传文件失败，session_id = %s,filename = %s,user_id = %s',
            session_id,filename,user_id
        )

        return JSONResponse(
            status_code=500,
            content={
            "success":False,
            "message":f'上传文件失败,请稍后重试。'
        })        
        



@app.post("/chat")## 每次 /chat 请求最终只保存一条用户消息和一条最终 AI 回复到 Redis
def chat(request : ChatRequest,user_id : str = Depends(get_current_user)):

    session_id = request.session_id
    if not user_owns_session(session_id,user_id):
        raise HTTPException(status_code=404,detail="会话不存在。")

    sessions_data = get_session(session_id)
    if sessions_data is None:
        return f"{request.session_id}不存在。"

    #增加turn_id，每一次调用chat都新增一个turn_id记录当前对话内容，与session_id不同
    turn_id = str(uuid4())

    #记录当前询问内容
    save_agent_turn(
        turn_id = turn_id,
        session_id=session_id,
        user_message=request.message
    )

    
    file_path = sessions_data['file_path']
    messages = sessions_data['messages']

    user_message = (
        f"当前需要分析的的CSV文件路径是：{file_path}\n"
        f"用户的问题:{request.message}"
    )

    messages.append(
        {
            'role':'user',
            'content':user_message
        }
    )

    #格式翻译，将json格式翻译成langchain的格式
    langchain_messages = []

    #is比较是否为同一个对象，==比较值是否相等
    for message  in sessions_data['messages']:
        if message['role'] == 'user':
            langchain_messages.append(HumanMessage(content=message['content']))
        elif message['role'] == 'assistant':
            langchain_messages.append(AIMessage(content = message['content']))

    #进入agent之前设置上下文标签管理，让agent调用的所有工具确保是同一个对话
    session_token = current_session_id.set(session_id)
    turn_token = current_turn_id.set(turn_id)


    try:
        #包含hunman，toolcall的所有消息,'把干净历史喂给agent'
        #调用deepseek模型，与大模型交互
        result = workflow.invoke(
            {
                'messages' : langchain_messages
            }
        )

    except Exception as e:
        logger.exception(
            "Agent执行失败，session = %s,turn_id = %s",
            session_id,turn_id
        )
        return JSONResponse(
            status_code=500,
            content={
                "success":False,
                "message":"Agent执行失败，请稍后再试。"
            }
        )

    finally:
        #清理上下文，确保其他询问调用不会重复使用同一个对话
        current_turn_id.reset(turn_token)
        current_session_id.reset(session_token)
        



    answer = result['answer']

    messages.append(
        {
            'role':'assistant',
            'content':answer
        }
    )

    sessions_data['messages'] = messages

    save_session(request.session_id,sessions_data)
    #查看对话剩余时间
    life_remain_time = get_session_ttl(session_id)
    
    return {
        'success':True,
        'session_id':session_id,
        'turn_id':turn_id,
        'answer':answer,
        'remain_time':life_remain_time     
    }


@app.post("/chat/stream")

def chat_stream(request : ChatRequest,user_id : str = Depends(get_current_user)):

    session_id  = request.session_id
    if not user_owns_session(session_id,user_id):
        raise HTTPException(status_code=404,detail="用户会话不存在。")
    session_data = get_session(session_id)

    #判断session是否存在
    if session_data is None:
        raise HTTPException(
            status_code=404,
            detail = "session不存在或已过期"
        )
    
    history = session_data.get("messages",[])#有就返回，没有就返回空列表
    langchain_messages = []

    for message in history:#把历史消息分别以user和assistant的身份保存在langchainmessages中,重新载入以往的历史聊天信息
        if message['role'] == 'user':
            langchain_messages.append(
                HumanMessage(content=message['content'])
            )
        elif message['role'] == 'assistant':
            langchain_messages.append(
                AIMessage(content=message['content'])
            )

    file_path = session_data['file_path']

    user_message = (
        f'当前需要分析的csv文件路径是：{file_path}\n'
        f'用户的问题：{request.message}'
                )
    
    langchain_messages.append(
        HumanMessage(content= user_message)
    )


#进入模型调用前，检查一下是否成功调用历史信息

    print('当前session_id:',session_id)
    print('当前用户问题:',request.message)
    print('当前csv数据地址：',session_data.get('file_path'))
    print('Redis历史消息数量：',len(history))
    print('历史输入最后一条数据：\n',langchain_messages[-1].content)


#接入deepseek模型 ,需要异步操作，因为等待大模型返回token需要时间，等待时间可以让出执行权  
    async def event_generator():
       answer_parts= []
       #用 ContextVar 保存"当前会话 ID"和"当前轮次 ID"，并发场景下每个任务读到的都是自己的值，不用在函数之间层层传参。
        #每开一次新对话就新创建一个turn_id
       turn_id = str(uuid4())
       session_token  = current_session_id.set(session_id)
       turn_token = current_turn_id.set(turn_id)
   
       try: 
            
            print("当前session_token：",current_session_id.get())
            print("当前turn_token:",current_turn_id.get())

            #记录当前询问内容
            await asyncio.to_thread(
                         save_agent_turn,
                         turn_id = turn_id,
                         session_id=session_id,
                         user_message=request.message
                )
            
            #核心调用大模型返回数据
            async for chunk,metadata in agent.astream(
                {"messages":langchain_messages},
                stream_mode="messages"
            ):
                if metadata.get('langgraph_node') != "model":
                    continue

                if isinstance(chunk.content,str) and chunk.content:
                    answer_parts.append(chunk.content)
                    data = json.dumps(
                        {"text":chunk.content},
                        ensure_ascii=False
                    )

                    yield f"event: token\ndata:{data}\n\n"
                    
            #拼接答案
            answer = "".join(answer_parts)

            updata_messages = [
                    *history,
                    {
                        'role':"user",
                        'content':user_message
                    },
                    {
                        'role':'assistant',
                        'content':answer
                    }
                ]

            session_data['messages'] = updata_messages#更新最近对话信息

            save_session(session_id,session_data)#存储最新对话
            
            yield "event:done\ndata:{}\n\n"


       except Exception:
            logger.exception("deepseek SSE生成失败。")
            yield (
                'event:error\n'
                'data:{"message":"生成失败"}\n\n'
            )

       finally:
           #重新设置新的turnid保存新的一轮对话
           current_turn_id.reset(turn_token)
           current_session_id.reset(session_token)
           
           
    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control":"no-cache"}
    ) 




@app.get("/auth/me")
def get_my_info(
    user_id :str = Depends(get_current_user)
):
    return {"user_id":user_id}




@app.post("/auth/register")
def register(request : RegisterRequest):
   user_id =  str(uuid4())
   hashed_password = hash_password(request.password)

   create_user(user_id,request.username,hashed_password)

   return {
       "user_id":user_id,
       "username":request.username
   }



@app.post("/auth/login")

def Login(request : LoginRequest):

   user  = get_user_by_username(request.username)

   if user == None:
       raise HTTPException(status_code=401,detail="用户名或密码错误。")

   user_id,username,password_hash = user

   if not verify_password(request.password,password_hash):
       raise HTTPException(status_code=401,detail="用户名或密码错误。")

    #登录成功，签发token
   token = create_access_token(str(user_id))

   return {
       "access_token":token,
       "token_type":"bearer"
   }

   


   






    







