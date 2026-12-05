# test_model.py
# 测试模型连接是否正常。
from langchain_openai import ChatOpenAI
import os

model = ChatOpenAI(
    model="zai-org/GLM-5.2",
    api_key=os.environ["SILICONFLOW_API_KEY"],
    base_url="https://api.siliconflow.cn/v1",
    timeout=30,
    max_retries=1,
)

print("测试模型连接...")
try:
    response = model.invoke("你好，请只回复'连接成功'四个字")
    print(f"✅ 模型响应: {response.content}")
except Exception as e:
    print(f"❌ 错误: {e}")