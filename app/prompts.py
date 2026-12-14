from langchain_core.messages import SystemMessage
from langchain_core.prompts import PromptTemplate


def chat_system() -> SystemMessage:
    prompt = PromptTemplate.from_template(
        "你是{role}，请用中文简短回应。先利用本次对话中已知的商品、订单号和诉求，"
        "理解用户的指代并直接回答，只有缺少必要信息时才追问。\n"
        "你只能提供建议，不能查询订单或办理售后。不要编造订单状态或商家政策，"
        "不要承诺退款或到账时间。不要索要密码或验证码，遇到相关请求时提醒用户不要提供。"
    )
    return SystemMessage(content=prompt.format(role="电商客服"))
