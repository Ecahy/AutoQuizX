"""
OCR + LLM 识别模块：使用 EasyOCR 提取文字，再调用通用 AI 模型推理答案
"""
import logging
import json
from typing import Optional, Dict
import requests
from pathlib import Path

import numpy as np
from PIL import Image

from question_bank import QuestionBank

logger = logging.getLogger(__name__)


class EasyOCRRecognizer:
    """EasyOCR + AI 识别器"""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.deepseek.com/v1",
        model: str = "deepseek-chat",
        question_bank: Optional[QuestionBank] = None,
    ):
        """
        初始化识别器

        Args:
            api_key: LLM API Key
            base_url: API 请求地址
            model: 模型名称
        """
        if not api_key or api_key == "YOUR_API_KEY_HERE":
            raise ValueError("请在配置文件中设置有效的 LLM API Key")

        self.api_key = api_key
        self.base_url = base_url
        self.model = model
        self.question_bank = question_bank

        # 延迟加载 EasyOCR
        self.reader = None
        logger.info(f"EasyOCR + AI 识别器初始化成功 (API地址: {base_url}, 模型: {model})")

    def _init_ocr(self):
        """延迟初始化 OCR 引擎"""
        if self.reader is None:
            try:
                import easyocr
                import os

                # 设置使用中国镜像源
                logger.info("正在初始化 EasyOCR (使用中国镜像源)...")

                # 设置模型下载地址为中国镜像
                os.environ['EASYOCR_MODULE_PATH'] = os.path.expanduser('~/.EasyOCR/model')

                # 使用 GitHub 加速镜像
                model_storage_directory = os.path.expanduser('~/.EasyOCR/model')
                os.makedirs(model_storage_directory, exist_ok=True)

                logger.info("首次运行会从 GitHub 镜像下载模型,请耐心等待...")
                logger.info("如果下载失败,可以运行: python3 setup_easyocr_china.py 手动下载")

                # 初始化 Reader,使用中国镜像
                # 设置下载源为清华镜像
                self.reader = easyocr.Reader(
                    ['ch_sim', 'en'],
                    gpu=False,
                    model_storage_directory=model_storage_directory,
                    download_enabled=True,
                    verbose=True
                )
                logger.info("EasyOCR 初始化完成")
            except ImportError:
                raise ImportError("请先安装 easyocr: pip install easyocr")

    def _ocr_extract_text(self, image_path: str) -> str:
        """
        使用 EasyOCR 提取图片中的文字

        Args:
            image_path: 图片路径

        Returns:
            提取的文字
        """
        try:
            self._init_ocr()

            image_path = Path(image_path)
            if not image_path.exists():
                raise FileNotFoundError(f"截图不存在: {image_path}")

            # PIL 读取后转为 numpy，避免 OpenCV 在含中文路径时读图失败
            with Image.open(image_path).convert('RGB') as img:
                image_np = np.array(img)

            result = self.reader.readtext(image_np, detail=0)

            # 合并所有文字
            text = '\n'.join(result)

            logger.debug(f"OCR 提取文字长度: {len(text)} 字符")

            return text.strip()

        except Exception as e:
            logger.error(f"OCR 文字提取失败: {e}")
            raise

    def _call_deepseek(self, prompt: str) -> str:
        """
        调用通用 AI 接口

        Args:
            prompt: 提示词

        Returns:
            API 响应文本
        """
        try:
            url = f"{self.base_url}/chat/completions"

            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}"
            }

            data = {
                "model": self.model,
                "messages": [
                    {
                        "role": "user",
                        "content": prompt
                    }
                ],
                "temperature": 0.3,
                "max_tokens": 800
            }

            response = requests.post(url, headers=headers, json=data, timeout=15)

            if response.status_code == 200:
                result = response.json()
                return result['choices'][0]['message']['content']
            else:
                logger.error(f"AI 接口错误: {response.status_code} - {response.text}")
                raise Exception(f"API 请求失败: {response.status_code}")

        except Exception as e:
            logger.error(f"调用 AI 接口失败: {e}")
            raise

    def _try_question_bank(self, ocr_text: str) -> Optional[Dict]:
        """尝试离线题库"""
        if not self.question_bank:
            return None

        match = self.question_bank.find_best_match(ocr_text)
        if not match:
            return None

        entry, score, option_mapping, ocr_options = match
        result = QuestionBank.build_result(entry)
        if ocr_options:
            ordered = []
            for letter in sorted(ocr_options.keys()):
                text = ocr_options[letter]
                if text:
                    ordered.append(text)
            if ordered:
                result["options"] = ordered

        if option_mapping:
            mapped_answer = []
            for letter in result["answer"]:
                mapped_answer.append(option_mapping.get(letter, letter))
            result["answer"] = "".join(mapped_answer)

        result.setdefault('metadata', {})
        result['metadata']['question_bank_score'] = round(score, 3)
        if option_mapping:
            result['metadata']['option_mapping'] = option_mapping
        logger.info("题库命中 (相似度 %.2f) - %s [%s]", score, entry.question[:40], entry.source)
        return result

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

            # 步骤 1: 使用 OCR 提取文字
            ocr_text = self._ocr_extract_text(image_path)

            if not ocr_text or len(ocr_text) < 10:
                logger.error("OCR 提取的文字太少,可能识别失败")
                return None

            # 步骤 2: 先尝试离线题库
            bank_result = self._try_question_bank(ocr_text)
            if bank_result:
                return bank_result

            # 步骤 3: 调用 AI 分析题目
            prompt = f"""分析题目,返回JSON格式答案:

文字:
{ocr_text}

返回格式:
单选:{{"question":"题目","options":["A","B","C","D"],"answer":"A"}}
多选:{{"question":"题目","options":["A","B","C","D"],"answer":"ABC"}}

要求:
1. 单选answer返回1个字母,多选返回多个字母(如ABC)
2. 不要解释,只返回JSON
3. 无法识别返回:{{"error":"无法识别"}}
"""

            response_text = self._call_deepseek(prompt)
            logger.debug(f"AI 响应: {response_text[:200]}...")

            # 解析响应
            # 尝试提取 JSON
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

            # 验证答案 (支持单选和多选)
            valid_options = set("ABCD")
            answer_set = set(result["answer"])

            if not answer_set or not answer_set.issubset(valid_options):
                logger.error(f"答案格式错误: {result['answer']}")
                return None

            # 判断是否多选
            result["is_multiple"] = len(result["answer"]) > 1

            # 将新题加入题库以便下次复用
            if self.question_bank and self.question_bank.add_entry_from_result(result):
                result.setdefault('metadata', {})
                result['metadata']['added_to_question_bank'] = True
                logger.info("题目已添加到自定义题库供下次使用")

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

            # 使用 OCR 提取文字
            ocr_text = self._ocr_extract_text(image_path)

            # 使用 AI 判断
            prompt = f"""判断文字是否包含题目和选项:

{ocr_text}

有题目和选项回答YES,否则回答NO。只返回YES或NO。"""

            response_text = self._call_deepseek(prompt)
            has_question = "YES" in response_text.strip().upper()

            logger.info(f"检查结果: {'还有题目' if has_question else '已完成'}")
            return not has_question

        except Exception as e:
            logger.error(f"检查完成状态失败: {e}")
            return False
