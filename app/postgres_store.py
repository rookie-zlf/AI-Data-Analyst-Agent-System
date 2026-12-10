import os
import psycopg
from dotenv import load_dotenv
import uuid
from app.auth import hash_password


load_dotenv()


def get_connection():
    conn = psycopg.connect(
        host=os.getenv("POSTGRES_HOST"),
        port=int(os.getenv("POSTGRES_PORT")),
        dbname=os.getenv("POSTGRES_DB"),
        user=os.getenv("POSTGRES_USER"),
        password=os.getenv("POSTGRES_PASSWORD")
    )
    return conn


def get_agent_connection():
    conn = psycopg.connect(
        host=os.getenv("POSTGRES_HOST"),
        port=int(os.getenv("POSTGRES_PORT")),
        dbname=os.getenv("POSTGRES_DB"),
        user = os.getenv("POSTGRES_AGENT_USER"),
        password = os.getenv("POSTGRES_AGENT_PASSWORD")
    )

    return conn


def create_file_record( 
        session_id : str,
        filename : str,
        file_path : str,
        user_id  : str
):
   
    #正常离开 with→ commit，异常离开 with→ rollback，由psycopg管理这个过程
   with get_connection() as conn:
        #自动保护写入数据，替代cursor.close()防止数据泄露
        with conn.cursor() as cursor:

            cursor.execute(
                """INSERT INTO files (session_id,filename,file_path,user_id) VALUES (%s,%s,%s,%s)"""
                ,
                (session_id,filename,file_path,user_id)
            )

    

def delete_file_record(session_id :str):
   with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "DELETE FROM files WHERE session_id = %s",
                (session_id,)
            )



def list_files(limit : int =10):
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT id,session_id,filename,created_at
                FROM files
                ORDER BY id
                LIMIT %s"""
                ,
                (limit,)
            ) 
            return cursor.fetchall()


def count_files():
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT COUNT(*) FROM files;
                """#统计表内所有信息
            )
            row = cursor.fetchone()#返回一个元组
            return row[0]


def count_files_by_names():
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT
                filename,
                COUNT(*) AS upload_count 
                FROM files
                GROUP BY filename
                ORDER BY upload_count DESC;
                """
            )
            return cursor.fetchall()


def execute_readonly_query(sql:str):#让llm生成查询语言，代码负责验证sql语言的对错
    sql_clean = sql.strip()
    sql_lower = sql_clean.lower()

    if not sql_lower.startswith('select'):
        raise ValueError("只允许执行SELECT查询")

    forbidden_keywords = [
        "insert",
        "update",
        "delete",
        "drop",
        "alter",
        "truncate",
        "create",
        "grant",
        "revoke"
    ]

    for keyword in forbidden_keywords:
        if keyword in sql_lower:
            raise ValueError(f"检测到危险sql关键字：{keyword}")

        
    if "limit" not in sql_lower:
        sql_clean = sql_clean.rstrip(";") + " LIMIT 100;"


    with get_agent_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(sql_clean)
            rows =  cursor.fetchall()
            columns = [
                desc.name for desc in cursor.description
            ]


    result = [
    dict(zip(columns,row)) #zip：一一对应 
    for row in rows
    ]
    return result



def get_database_schema():
    with get_agent_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
            SELECT 
                table_name,
                column_name,
                data_type 
            FROM information_schema.columns
            WHERE table_schema ='public'
            ORDER BY table_name,ordinal_position;
    """
            )#information_schema.columns,PostgreSQL 用来描述“数据库里有哪些表、每张表有哪些列”的系统信息表。

            rows = cursor.fetchall()

    schema = {}

    for table_name,column_name,data_type in rows:
        if table_name not in schema:
            schema[table_name] = []

        schema[table_name].append(
            {
                'column':column_name,
                'type':data_type
            }
        )

    return schema


#def save_sql_query_log():
 #   session_id:str,


def save_agent_turn(
        turn_id :str,
        session_id:str,
        user_message:str
):
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                    INSERT INTO agent_turns(
                    turn_id,
                    session_id,
                    user_message)
                    values(
                    %s,%s,%s)
                """,
                (turn_id,session_id,user_message)
            )



#保存当前查询记录
def save_sql_query_log(
        turn_id : str,
        session_id : str,
        sql_text :str,
        status :str,
        source:str,
        tool_name:str,
        error_message : str | None = None
):
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO sql_query_logs (
                turn_id,
                session_id,
                sql_text,
                status,
                source,
                tool_name,
                error_message
                )VALUES(
                %s,%s,%s,%s,%s,%s,%s)
                """,
                (
                    turn_id,
                    session_id,
                    sql_text,
                    status,
                    source,
                    tool_name,
                    error_message
                )
            )




def create_user(user_id:str,username:str,password_hash:str) -> None:
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO users (
                id,
                username,
                password_hash
                ) VALUES(
                %s,%s,%s
                )
                """,
                (
                    user_id,
                    username,
                    password_hash
                )
            )



def get_user_by_username(username : str) :

    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT id,username,password_hash
                FROM users
                WHERE username =%s;
                """
                ,
                (username,)
            )

            return cursor.fetchone()




def user_owns_session(sessiom_id : str,user_id : str) -> bool:
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                #SELECT 1 表示每找到一条匹配记录就返回数字 1。这里只关心记录是否存在，所以用 LIMIT 1 最多取一条。
                """
                SELECT 1
                FROM files
                WHERE session_id = %s AND user_id = %s
                LIMIT 1
                """,
                (sessiom_id,user_id)
            )

            return cursor.fetchone() is not None



if __name__ == "__main__":
    print(execute_readonly_query("SELECT current_user AS db_user"))

    print(execute_readonly_query("""
                                SELECT region,SUM(amount) AS total
                                FROM public.agent_demo_sales
                                GROUP BY region
                                ORDER BY region
                                    """))


    print(execute_readonly_query("""
        SELECT
            has_any_column_privilege('public.users', 'SELECT') AS can_read_users,
            has_any_column_privilege('public.files', 'SELECT') AS can_read_files,
            has_any_column_privilege('public.agent_demo_sales', 'SELECT') AS can_read_sales
    """))

    print(get_database_schema())
        

