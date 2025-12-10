import json
import os
import re
import tempfile
import uuid
from datetime import datetime
import shutil
import requests
import pymysql

import ffmpeg
import whisper
from langchain_core.messages import SystemMessage, HumanMessage
from langchain_openai import ChatOpenAI
import dotenv
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional, Union

# ---------------------- 基础配置 ----------------------
# 加载环境变量
dotenv.load_dotenv()
os.environ["OPENAI_API_KEY"] = os.getenv("api_key")
os.environ["OPENAI_API_BASE"] = os.getenv("base_url")

# 初始化FastAPI
app = FastAPI(title="视频剪辑处理API", version="1.0")

# 跨域配置（允许前端调用）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 生产环境替换为具体域名
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 全局模型初始化（避免重复加载）
llm = ChatOpenAI(model="qwen-plus")
whisper_model = whisper.load_model("small")

# 配置项
TEMP_VIDEO_DIR = os.path.join(tempfile.gettempdir(), "video_tasks")  # 临时视频存储目录
os.makedirs(TEMP_VIDEO_DIR, exist_ok=True)

# ---------------------- 数据库操作 ----------------------
def get_mysql_conn():
    """创建MySQL连接"""
    try:
        return pymysql.connect(
            host=os.getenv("MYSQL_HOST"),
            port=int(os.getenv("MYSQL_PORT")),
            user=os.getenv("MYSQL_USER"),
            password=os.getenv("MYSQL_PASSWORD"),
            database=os.getenv("MYSQL_DB_NAME"),
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor  # 返回字典格式
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"数据库连接失败：{str(e)}")

def insert_video_task(original_path: str, task_id: str, process_status: str = "pending"):
    """插入视频任务记录（扩展video_info表，增加task_id字段）"""
    conn = get_mysql_conn()
    try:
        with conn.cursor() as cursor:
            sql = """
                INSERT INTO video_info (original_path, task_id, process_status, created_at)
                VALUES (%s, %s, %s, %s)
            """
            cursor.execute(sql, (original_path, task_id, process_status, datetime.now()))
            conn.commit()
            return cursor.lastrowid
    finally:
        conn.close()

def update_video_task(task_id: str, **kwargs):
    """更新任务状态"""
    conn = get_mysql_conn()
    try:
        with conn.cursor() as cursor:
            update_fields = ", ".join([f"`{k}`=%s" for k in kwargs.keys()])
            sql = f"UPDATE video_info SET {update_fields} WHERE task_id=%s"
            values = list(kwargs.values()) + [task_id]
            cursor.execute(sql, values)
            conn.commit()
            return cursor.rowcount > 0
    finally:
        conn.close()

def get_video_task(task_id: str):
    """查询任务详情"""
    conn = get_mysql_conn()
    try:
        with conn.cursor() as cursor:
            sql = """
                SELECT id, task_id, original_path, output_path, video_duration, 
                       process_status, process_error, process_time, created_at
                FROM video_info WHERE task_id=%s
            """
            cursor.execute(sql, (task_id,))
            return cursor.fetchone()
    finally:
        conn.close()

def insert_transcript_segments(video_id: int, transcript_segments: list):
    """批量插入转写片段"""
    conn = get_mysql_conn()
    try:
        with conn.cursor() as cursor:
            sql = """
                INSERT INTO video_transcript_segments (video_id, start_time, end_time, transcript_text)
                VALUES (%s, %s, %s, %s)
            """
            data = [(video_id, seg["start"], seg["end"], seg["text"]) for seg in transcript_segments]
            cursor.executemany(sql, data)
            conn.commit()
    finally:
        conn.close()

def insert_delete_segments(video_id: int, delete_segments: list):
    """批量插入删除片段"""
    conn = get_mysql_conn()
    try:
        with conn.cursor() as cursor:
            sql = """
                INSERT INTO video_delete_segments (video_id, start_time, end_time, delete_reason)
                VALUES (%s, %s, %s, %s)
            """
            data = [(video_id, seg["start"], seg["end"], seg["reason"]) for seg in delete_segments]
            cursor.executemany(sql, data)
            conn.commit()
    finally:
        conn.close()

# ---------------------- 工具函数 ----------------------
def time_str_to_seconds(time_str: str) -> float:
    """时间戳转秒数"""
    pattern = r"(\d+):(\d+\.\d+)"
    match = re.match(pattern, time_str)
    if not match:
        try:
            return round(float(time_str), 1)
        except ValueError:
            raise Exception(f"无效时间格式：{time_str}")
    minutes = int(match.group(1))
    seconds = float(match.group(2))
    total_seconds = minutes * 60 + seconds
    return round(total_seconds, 1)

def download_video_from_url(url: str, save_path: str) -> str:
    """从URL下载视频到本地"""
    try:
        response = requests.get(url, stream=True, timeout=30)
        response.raise_for_status()
        with open(save_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)
        return save_path
    except Exception as e:
        raise Exception(f"下载视频失败：{str(e)}")

def transcribe_video_with_whisper(video_path: str) -> list:
    """视频转写"""
    result = whisper_model.transcribe(
        video_path,
        verbose=True,
        word_timestamps=True
    )
    return [
        {
            "start": segment["start"],
            "end": segment["end"],
            "text": segment["text"].strip()
        }
        for segment in result["segments"]
    ]

def analyze_transcript_with_llm(transcript_segments):
    """
    :param transcript_segments: 这个参数接收的是Whisper输出的带时间戳文本片段，每个区间代表有字幕
    :return: 需删除的片段列表（包含start/end/reason）
    """
    # System Prompt 强化漏检约束
    system_prompt = """
       你是极致严谨的视频剪辑文本分析专家，核心指令：
       1. 第一步：将输入文本中所有繁体中文转换为简体中文（仅预处理，不修改时间戳）；
       2. 第二步：梳理所有片段的时间轴，100%找出所有空白片段，无任何遗漏；举个例子[3.9 --> 7.7] [9.8 --> 10.4] 之间 7.7 到 9.8 之间就是空白片段；
       3. 仅输出纯JSON数组，无任何额外内容（无换行、无注释、无说明）；
       4. 时间戳严格保留1位小数，与输入完全一致，不得修改；
       5. 删除原因仅允许：空白片段/重复啰嗦，无其他表述。
       """

    # User Prompt 精准定义「全量空白片段」（修正F-string转义+格式错误）
    user_prompt = f"""
       任务：分析带时间戳的视频转写文本，100%找全并标记所有需删除的片段，核心先解决「空白片段漏检」问题。

       ### 第一步：明确核心定义（必须严格遵守）
       ▶ 有效片段：文本包含完整语义（如「我最喜爱的节日是春节」「可以一起坐下来包饺子」），非单字/碎词/空白；
       ▶ 空白片段：    
          1. 时间间隙类空白：
             - 所有有效片段之间的时间戳间隙（无论间隙长短，只要无文本覆盖，均为空白片段）；
             - 示例：[3.9 --> 7.7] [9.8 --> 10.4] 之间 7.7 到 9.8 之间就是空白片段

       ### 第二步：其他需删除的片段类型
       ▶ 重复啰嗦片段：
          - 讲错话的修正铺垫（如「我刚才说的不对」）；
          - 口误/表达错误的内容。
          - 与上一句重复的语句

       ### 第三步：输出格式（必须严格遵守，无任何例外）
       [
           {{
               "start": 片段开始时间（以01:05.100格式，分：秒：毫秒,注意时间的进位,不允许出现秒数超过59的情况，比如不能写00:61.800，需转换为01:01.800；）,
               "end": 片段结束时间（以01:05.100格式，分：秒：毫秒，注意时间的进位，不允许出现秒数超过59的情况，比如不能写00:61.800，需转换为01:01.800；
）,
               "reason": "删除原因（仅可选：空白片段/重复啰嗦）"
           }}
       ]

       ### 第四步：强制校验规则（避免漏检）
       1. 先列出所有输入片段的时间轴，再逐一排查：
          - 检查每两个连续片段的「前一个end」和「后一个start」之间的间隙，全部标记为空白片段，比如在[00:03.920 --> 00:06.740] [00:09.820 --> 00:10.420] 之间 00:06.740 到 00:09.820 之间就是空白片段，那么{{"start": 00:06.740, "end": 0:09.820 , "reason": "空白片段"}}；
          - 如01:05.100；注意时间进位，不允许出现秒数超过59的情况，比如不能写00:61.800，需转换为01:01.800
       2. 仅删除必要片段，保留核心语义；
       3. 无需要删除的片段时，仅返回空数组[]。

       ### 输入的转写文本片段：
       {json.dumps(transcript_segments, ensure_ascii=False)}
       """
    try:
        response = llm.invoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ])
        raw_output = response.content.strip()
        delete_segments = json.loads(raw_output)

        # 强制修正时间格式和精度
        normalized_segments = []
        for seg in delete_segments:
            # 转换时间格式为秒数并保留1位小数
            start = time_str_to_seconds(str(seg["start"]))
            end = time_str_to_seconds(str(seg["end"]))
            # 校验删除原因
            reason = seg["reason"]
            if reason not in ["空白片段", "重复啰嗦"]:
                raise Exception(f"无效删除原因：{reason}，仅允许空白片段/重复啰嗦")
            normalized_segments.append({
                "start": start,
                "end": end,
                "reason": reason
            })
        return normalized_segments

    except json.JSONDecodeError as e:
        raise Exception(f"JSON解析失败，原始输出：{raw_output}，错误：{e}")
    except Exception as e:
        raise Exception(f"分析失败：{str(e)}")

def clip_video(video_path: str, delete_segments: list, output_path: str) -> str:
    """视频剪辑"""
    probe = ffmpeg.probe(video_path)
    video_info = next(stream for stream in probe["streams"] if stream["codec_type"] == "video")
    total_duration = float(video_info["duration"])

    keep_segments = []
    current_start = 0.0
    delete_segments_sorted = sorted(delete_segments, key=lambda x: x["start"])

    for delete in delete_segments_sorted:
        delete_start = delete["start"]
        delete_end = delete["end"]
        if delete_start > current_start:
            keep_segments.append({
                "start": current_start,
                "end": delete_start
            })
        current_start = delete_end

    if current_start < total_duration:
        keep_segments.append({
            "start": current_start,
            "end": total_duration
        })

    if not keep_segments:
        raise Exception("无需要保留的视频片段")

    temp_dir = tempfile.mkdtemp()
    concat_file_path = os.path.join(temp_dir, "concat_list.txt")
    temp_video_paths = []

    try:
        with open(concat_file_path, "w", encoding="utf-8") as f:
            for idx, seg in enumerate(keep_segments):
                temp_video_path = os.path.join(temp_dir, f"temp_{idx}.mp4")
                (
                    ffmpeg
                    .input(video_path, ss=seg["start"], to=seg["end"])
                    .output(temp_video_path, c="copy")
                    .overwrite_output()
                    .run(quiet=True)
                )
                temp_video_paths.append(temp_video_path)
                f.write(f"file '{temp_video_path}'\n")

        (
            ffmpeg
            .input(concat_file_path, format="concat", safe=0)
            .output(output_path, c="copy")
            .overwrite_output()
            .run(quiet=True)
        )
        return output_path
    finally:
        # 清理临时文件
        for temp_path in temp_video_paths:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        if os.path.exists(concat_file_path):
            os.remove(concat_file_path)
        if os.path.exists(temp_dir):
            os.rmdir(temp_dir)

# ---------------------- 后台任务处理 ----------------------
def process_video_task(task_id: str, video_path: str, output_dir: str = None):
    """后台执行视频处理任务"""
    # 默认输出路径：临时目录 + task_id + .mp4
    if output_dir is None:
        output_dir = TEMP_VIDEO_DIR
    output_path = os.path.join(output_dir, f"{task_id}_processed.mp4")

    try:
        # 1. 更新任务状态为处理中
        update_video_task(task_id, process_status="processing")

        # 2. 获取视频时长
        probe = ffmpeg.probe(video_path)
        video_info = next(stream for stream in probe["streams"] if stream["codec_type"] == "video")
        total_duration = round(float(video_info["duration"]), 1)
        update_video_task(task_id, video_duration=total_duration)

        # 3. 视频转写
        transcript_segments = transcribe_video_with_whisper(video_path)
        # 获取video_id
        task_info = get_video_task(task_id)
        insert_transcript_segments(task_info["id"], transcript_segments)

        # 4. 分析删除片段
        delete_segments = analyze_transcript_with_llm(transcript_segments)
        insert_delete_segments(task_info["id"], delete_segments)

        # 5. 剪辑视频
        clip_video(video_path, delete_segments, output_path)

        # 6. 更新任务为成功
        update_video_task(
            task_id,
            process_status="success",
            output_path=output_path,
            process_time=datetime.now()
        )

    except Exception as e:
        # 更新任务为失败
        update_video_task(
            task_id,
            process_status="failed",
            process_error=str(e),
            process_time=datetime.now()
        )
    finally:
        # 可选：删除原始临时视频文件（如需保留可注释）
        if os.path.exists(video_path) and "temp_" in video_path:
            os.remove(video_path)

# ---------------------- API接口 ----------------------
class TaskResponse(BaseModel):
    """任务响应模型"""
    code: int = 200
    msg: str
    data: Optional[dict]

@app.post("/api/video/tasks", response_model=TaskResponse)
async def submit_video_task(
    background_tasks: BackgroundTasks,
    video_file: Optional[UploadFile] = File(None),
    video_url: Optional[str] = Form(None),
    output_dir: Optional[str] = Form(None)
):
    """
    提交视频处理任务
    - 支持：上传视频文件 OR 传入视频URL
    - 参数：
      video_file: 视频文件（优先级高于URL）
      video_url: 视频URL
      output_dir: 剪辑后视频输出目录（可选，默认临时目录）
    """
    # 校验输入
    if not video_file and not video_url:
        raise HTTPException(status_code=400, detail="必须提供视频文件或视频URL")

    # 生成唯一任务ID
    task_id = str(uuid.uuid4())

    try:
        # 处理视频文件/URL，保存到本地
        if video_file:
            # 保存上传的视频文件
            video_path = os.path.join(TEMP_VIDEO_DIR, f"temp_{task_id}_{video_file.filename}")
            with open(video_path, "wb") as f:
                shutil.copyfileobj(video_file.file, f)
        else:
            # 从URL下载视频
            video_path = os.path.join(TEMP_VIDEO_DIR, f"temp_{task_id}.mp4")
            download_video_from_url(video_url, video_path)

        # 插入任务记录
        insert_video_task(original_path=video_path, task_id=task_id, process_status="pending")

        # 提交后台任务
        background_tasks.add_task(process_video_task, task_id, video_path, output_dir)

        return {
            "code": 200,
            "msg": "任务提交成功",
            "data": {"task_id": task_id, "tip": "任务已后台执行，可通过GET /api/video/tasks/{task_id}查询状态"}
        }

    except Exception as e:
        return {
            "code": 500,
            "msg": f"任务提交失败：{str(e)}",
            "data": {"task_id": task_id}
        }

@app.get("/api/video/tasks/{task_id}", response_model=TaskResponse)
async def query_video_task(task_id: str):
    """查询任务进度/状态"""
    task_info = get_video_task(task_id)
    if not task_info:
        raise HTTPException(status_code=404, detail="任务不存在")

    # 构造返回数据
    return {
        "code": 200,
        "msg": "查询成功",
        "data": {
            "task_id": task_info["task_id"],
            "original_path": task_info["original_path"],
            "output_path": task_info["output_path"],
            "video_duration": task_info["video_duration"],
            "status": task_info["process_status"],  # pending/processing/success/failed
            "error_msg": task_info["process_error"],
            "create_time": task_info["created_at"].strftime("%Y-%m-%d %H:%M:%S") if task_info["created_at"] else None,
            "finish_time": task_info["process_time"].strftime("%Y-%m-%d %H:%M:%S") if task_info["process_time"] else None
        }
    }

# ---------------------- 启动服务 ----------------------
if __name__ == '__main__':
    import uvicorn
    # 启动FastAPI服务，默认端口8000
    uvicorn.run(
        app="__main__:app",
        host="0.0.0.0",  # 允许外部访问
        port=8000,
        reload=True  # 开发环境开启热重载，生产环境关闭
    )