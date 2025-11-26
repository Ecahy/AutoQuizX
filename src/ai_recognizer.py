"""
AI 识别模块 - 使用 OpenAI API 识别题目并返回答案
"""
import base64
import logging
import json
from typing import Optional, Dict
from openai import OpenAI

logger = logging.getLogger(__name__)


class AIRecognizer:
    """OpenAI AI 识别器"""

    def __init__(self, api_key: str, base_url: str = "https://api.openai.com/v1", model: str = "gpt-4o"):
        """
        初始化 AI 识别器

        Args:
            api_key: OpenAI API Key
            base_url: API 请求地址
            model: 模型名称 (推荐: gpt-4o, gpt-4-vision-preview, gpt-4-turbo)
        """
        if not api_key or api_key == "YOUR_API_KEY_HERE":
            raise ValueError("请在配置文件中设置有效的 OpenAI API Key")

        self.client = OpenAI(
            api_key=api_key,
            base_url=base_url
        )
        self.model = model
        logger.info(f"OpenAI AI 识别器初始化成功 (API地址: {base_url}, 模型: {model})")

    def _encode_image(self, image_path: str) -> str:
        """
        将图片编码为 base64

        Args:
            image_path: 图片路径

        Returns:
            base64 编码的图片
        """
        try:
            with open(image_path, 'rb') as f:
                return base64.standard_b64encode(f.read()).decode('utf-8')
        except Exception as e:
            logger.error(f"图片编码失败: {e}")
            raise

    def recognize_question(self, image_path: str) -> Optional[Dict]:
        """
        识别题目图片并返回答案

        Args:
            image_path: 题目截图路径

        Returns:
            包含题目信息和答案的字典,格式:
            {
                "question": "题目内容",
                "options": ["A选项", "B选项", "C选项", "D选项"],
                "answer": "A",  # 或 B, C, D
                "explanation": "解释"
            }
            如果识别失败返回 None
        """
        try:
            logger.info(f"正在识别题目: {image_path}")

            # 编码图片
            image_data = self._encode_image(image_path)

            # 获取图片格式
            ext = image_path.lower().split('.')[-1]
            if ext == 'jpg':
                ext = 'jpeg'

            # 调用 OpenAI API
            response = self.client.chat.completions.create(
                model=self.model,
                max_tokens=1024,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/{ext};base64,{image_data}"
                                }
                            },
                            {
                                "type": "text",
                                "text": """请分析这道题目的图片,按照以下 JSON 格式返回答案:

{
    "question": "题目内容",
    "options": ["A选项内容", "B选项内容", "C选项内容", "D选项内容"],
    "answer": "正确答案的选项字母(A/B/C/D)",
    "explanation": "简短的解释"
}

要求:
1. 仔细阅读题目和所有选项
2. 选择最合适的答案
3. answer 字段只返回单个字母: A, B, C 或 D
4. 如果选项少于4个,options 数组相应减少
5. 只返回 JSON 格式,不要有其他文字

如果图片中没有题目或无法识别,返回:
{"error": "无法识别题目"}
"""
                            }
                        ],
                    }
                ],
            )

            # 解析响应
            response_text = response.choices[0].message.content.strip()
            logger.info(f"OpenAI 响应: {response_text}")

            # 尝试提取 JSON
            # 有些时候 Claude 会在 JSON 前后加上 markdown 代码块
            if "```json" in response_text:
                response_text = response_text.split("```json")[1].split("```")[0].strip()
            elif "```" in response_text:
                response_text = response_text.split("```")[1].split("```")[0].strip()

            result = json.loads(response_text)

            # 检查是否有错误
            if "error" in result:
                logger.error(f"识别失败: {result['error']}")
                return None

            # 验证返回格式
            if not all(key in result for key in ["question", "options", "answer"]):
                logger.error("返回格式不完整")
                return None

            # 标准化答案格式
            result["answer"] = result["answer"].upper().strip()
            if result["answer"] not in ["A", "B", "C", "D"]:
                logger.error(f"答案格式错误: {result['answer']}")
                return None

            logger.info(f"识别成功 - 题目: {result['question'][:50]}...")
            logger.info(f"推荐答案: {result['answer']}")

            return result

        except json.JSONDecodeError as e:
            logger.error(f"JSON 解析失败: {e}\n响应内容: {response_text}")
            return None
        except Exception as e:
            logger.error(f"题目识别失败: {e}")
            return None

    def recognize_completion_status(self, image_path: str) -> bool:
        """
        识别是否已经没有题目了(答题完成)

        Args:
            image_path: 截图路径

        Returns:
            True 表示已完成,False 表示还有题目
        """
        try:
            logger.info("检查是否还有题目...")

            image_data = self._encode_image(image_path)
            ext = image_path.lower().split('.')[-1]
            if ext == 'jpg':
                ext = 'jpeg'

            response = self.client.chat.completions.create(
                model=self.model,
                max_tokens=100,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/{ext};base64,{image_data}"
                                }
                            },
                            {
                                "type": "text",
                                "text": """请判断这个屏幕截图中是否还有答题界面(包含题目和选项)。

只回答 YES 或 NO:
- YES: 屏幕中有题目和选项,可以继续答题
- NO: 屏幕中没有题目,可能显示"答题完成"、成绩页面、或其他非答题界面

只返回 YES 或 NO,不要有其他文字。"""
                            }
                        ],
                    }
                ],
            )

            response_text = response.choices[0].message.content.strip().upper()
            has_question = "YES" in response_text

            logger.info(f"检查结果: {'还有题目' if has_question else '已完成'}")
            return not has_question

        except Exception as e:
            logger.error(f"检查完成状态失败: {e}")
            return False
