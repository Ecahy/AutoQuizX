#!/usr/bin/env python3
"""
通用自动答题脚本 - OCR + AI 推理
通过 ADB 控制设备截屏，OCR 提取文字后交给大模型/题库分析并自动答题
"""
import os
import sys
import json
import time
import logging
from pathlib import Path
from datetime import datetime
from typing import Dict, Optional

from adb_controller import ADBController
from question_bank import QuestionBank

try:
    import easyocr  # noqa: F401 (用于检测是否安装)
    from easyocr_recognizer import EasyOCRRecognizer
    OCR_RECOGNIZER_CLASS = EasyOCRRecognizer
    print("使用 EasyOCR + AI 识别器")
except ImportError as exc:
    print("错误: 需要 easyocr 依赖，请先运行 `pip install easyocr`")
    print(f"详细信息: {exc}")
    sys.exit(1)


# 配置日志
BASE_DIR = Path(__file__).resolve().parent.parent


def setup_logging():
    """设置日志格式"""
    log_dir = BASE_DIR / "logs"
    os.makedirs(log_dir, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = log_dir / f"auto_answer_generic_{timestamp}.log"

    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(message)s',
        handlers=[
            logging.FileHandler(log_file, encoding='utf-8'),
            logging.StreamHandler(sys.stdout)
        ]
    )
    return str(log_file)


class AutoAnswerBot:
    """自动答题机器人 - OCR + AI 版本"""

    def __init__(self, config_path: Optional[str] = None):
        """
        初始化答题机器人

        Args:
            config_path: 配置文件路径
        """
        self.logger = logging.getLogger(__name__)
        if config_path is None:
            config_path = BASE_DIR / "config.json"
        config_path = Path(config_path)
        if not config_path.is_absolute():
            config_path = BASE_DIR / config_path
        self.config_path = config_path
        self.config = self._load_config(config_path)
        if self.config.get("adb_path"):
            self.config["adb_path"] = self._resolve_path(self.config["adb_path"])
        self.adb = ADBController(self.config.get("adb_device"), adb_path=self.config.get("adb_path"))
        self.base_dir = BASE_DIR

        # 加载本地题库
        qb_config = self.config.get("question_bank", {})
        self.question_bank = None
        if qb_config.get("enabled", True):
            directory = self._resolve_path(qb_config.get("directory", "./题库"))
            min_similarity = qb_config.get("min_similarity", 0.78)
            custom_store = self._resolve_path(qb_config.get("custom_store", "./question_bank_custom.json"))
            allow_updates = qb_config.get("allow_updates", True)
            try:
                self.question_bank = QuestionBank(
                    directory,
                    min_similarity=min_similarity,
                    custom_store=custom_store,
                    allow_updates=allow_updates
                )
                if len(self.question_bank) == 0:
                    self.logger.warning("题库为空,将完全依赖远程 AI")
            except Exception as e:
                self.logger.error(f"加载题库失败: {e}")
                self.question_bank = None

        # 初始化 OCR + AI 识别器
        api_base_url = self.config.get("api_base_url", "https://api.deepseek.com/v1")
        model_name = self.config.get("model_name", "deepseek-chat")
        api_key = self.config.get("api_key") or self.config.get("deepseek_api_key")

        recognizer_kwargs = {
            "base_url": api_base_url,
            "model": model_name
        }
        if self.question_bank:
            recognizer_kwargs["question_bank"] = self.question_bank

        self.logger.info("使用 OCR 识别器: %s", OCR_RECOGNIZER_CLASS.__name__)
        try:
            self.ai = OCR_RECOGNIZER_CLASS(api_key, **recognizer_kwargs)
        except TypeError:
            recognizer_kwargs.pop("question_bank", None)
            self.logger.warning("当前 OCR 识别器不支持题库功能,已禁用题库")
            self.ai = OCR_RECOGNIZER_CLASS(api_key, **recognizer_kwargs)

        self.screenshot_path = self._resolve_path(self.config["screenshot_path"])
        self.config["screenshot_path"] = self.screenshot_path
        self.screenshot_dir = os.path.dirname(self.screenshot_path)
        os.makedirs(self.screenshot_dir, exist_ok=True)

        self.stats = {
            "total_questions": 0,
            "answered": 0,
            "failed": 0,
            "start_time": datetime.now()
        }

    def _load_config(self, config_path: str) -> Dict:
        """加载配置文件"""
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                config = json.load(f)

            # 检查必要的配置项
            api_key = config.get("api_key") or config.get("deepseek_api_key")
            if not api_key or api_key == "YOUR_DEEPSEEK_API_KEY_HERE":
                raise ValueError("请在配置文件中设置 LLM API Key")

            self.logger.info("配置文件加载成功")
            return config

        except FileNotFoundError:
            self.logger.error(f"配置文件不存在: {config_path}")
            raise
        except json.JSONDecodeError as e:
            self.logger.error(f"配置文件格式错误: {e}")
            raise

    def _resolve_path(self, path_value: str) -> str:
        path = Path(path_value)
        if not path.is_absolute():
            path = BASE_DIR / path
        return str(path)

    def _get_answer_position(self, answer: str) -> Optional[Dict[str, int]]:
        """
        获取答案选项的坐标

        Args:
            answer: 答案字母 (A/B/C/D)

        Returns:
            包含 x, y 坐标的字典
        """
        option_map = {
            "A": "option_a",
            "B": "option_b",
            "C": "option_c",
            "D": "option_d"
        }

        option_key = option_map.get(answer.upper())
        if not option_key:
            self.logger.error(f"无效的答案选项: {answer}")
            return None

        return self.config["answer_positions"].get(option_key)

    def answer_one_question(self) -> bool:
        """
        回答一道题目

        Returns:
            是否成功
        """
        try:
            # 1. 截图
            screenshot_path = self.screenshot_path
            if not self.adb.screenshot(screenshot_path):
                self.logger.error("截图失败")
                return False

            # 可选: 保存历史截图（禁用以提速）
            if self.config.get("save_history_screenshots", False):
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                history_path = os.path.join(self.screenshot_dir,
                                           f"question_{self.stats['total_questions'] + 1}_{timestamp}.png")
                import shutil
                shutil.copy(screenshot_path, history_path)

            # 2. OCR + AI 识别题目
            result = self.ai.recognize_question(screenshot_path)
            if not result:
                self.logger.error("题目识别失败")
                self.stats["failed"] += 1
                return False

            # 3. 显示题目信息（简化输出）
            answer_text = result['answer']
            is_multiple = result.get('is_multiple', False)

            if self.config.get("verbose_logging", False):
                self.logger.info("=" * 60)
                self.logger.info(f"题目: {result['question']}")
                for i, option in enumerate(result['options']):
                    self.logger.info(f"  {chr(65 + i)}. {option}")
                if is_multiple:
                    self.logger.info(f"AI 推荐答案: {answer_text} (多选)")
                else:
                    self.logger.info(f"AI 推荐答案: {answer_text}")
                if result.get('explanation'):
                    self.logger.info(f"理由: {result['explanation']}")
            else:
                self.logger.info(f"题 {self.stats['total_questions'] + 1}: {result['question'][:30]}... → {answer_text}")

            # 4. 点击答案
            if is_multiple:
                # 多选题: 依次点击每个选项
                for answer_letter in answer_text:
                    answer_pos = self._get_answer_position(answer_letter)
                    if not answer_pos:
                        self.logger.error(f"无法获取选项 {answer_letter} 的坐标")
                        return False

                    if not self.adb.tap(answer_pos['x'], answer_pos['y']):
                        self.logger.error(f"点击选项 {answer_letter} 失败")
                        return False

                    time.sleep(0.15)  # 多选每个选项之间短暂延迟
            else:
                # 单选题: 点击一个选项
                answer_pos = self._get_answer_position(answer_text)
                if not answer_pos:
                    self.logger.error("无法获取答案坐标")
                    return False

                if not self.adb.tap(answer_pos['x'], answer_pos['y']):
                    self.logger.error("点击答案失败")
                    return False

            time.sleep(self.config.get("delay_after_click", 0.8))

            # 5. 点击下一题按钮
            next_btn = self.config["next_button"]
            if not self.adb.tap(next_btn['x'], next_btn['y']):
                self.logger.error("点击下一题失败")
                return False

            time.sleep(self.config.get("delay_after_next", 0.8))

            self.stats["total_questions"] += 1
            self.stats["answered"] += 1
            self.logger.info(f"第 {self.stats['total_questions']} 题完成")

            return True

        except Exception as e:
            self.logger.error(f"答题过程出错: {e}", exc_info=True)
            self.stats["failed"] += 1
            return False

    def check_completion(self) -> bool:
        """
        检查是否已完成所有题目

        Returns:
            True 表示已完成
        """
        try:
            screenshot_path = self.config["screenshot_path"]
            if not self.adb.screenshot(screenshot_path):
                return False

            return self.ai.recognize_completion_status(screenshot_path)

        except Exception as e:
            self.logger.error(f"检查完成状态失败: {e}")
            return False

    def run(self, max_questions: int = 100):
        """
        运行自动答题

        Args:
            max_questions: 最多答题数量(防止无限循环)
        """
        self.logger.info("=" * 60)
        self.logger.info("自动答题脚本启动 (OCR + AI)")
        self.logger.info("=" * 60)

        try:
            # 显示设备信息
            width, height = self.adb.get_screen_size()
            self.logger.info(f"设备屏幕尺寸: {width}x{height}")

            # 开始答题循环
            retry_count = self.config.get("retry_count", 3)

            for i in range(max_questions):
                if self.config.get("verbose_logging", False):
                    self.logger.info(f"\n正在处理第 {i + 1} 题...")

                # 检查是否完成（仅在每10题或失败时检查，减少开销）
                if self.config.get("check_completion", False) and (i % 10 == 0 or (i > 0 and not success)):
                    if self.check_completion():
                        self.logger.info("检测到答题已完成!")
                        break

                # 答题,失败则重试
                success = False
                for attempt in range(retry_count):
                    if self.answer_one_question():
                        success = True
                        break
                    else:
                        if attempt < retry_count - 1:
                            self.logger.warning(f"第 {attempt + 1} 次尝试失败,重试中...")
                            time.sleep(2)

                if not success:
                    self.logger.error(f"第 {i + 1} 题失败次数过多,跳过")
                    # 尝试点击下一题继续
                    next_btn = self.config["next_button"]
                    self.adb.tap(next_btn['x'], next_btn['y'])
                    time.sleep(0.5)

            else:
                self.logger.warning(f"已达到最大题目数量 {max_questions},停止答题")

        except KeyboardInterrupt:
            self.logger.info("\n用户中断答题")
        except Exception as e:
            self.logger.error(f"运行出错: {e}", exc_info=True)
        finally:
            self._print_stats()

    def _print_stats(self):
        """打印统计信息"""
        duration = datetime.now() - self.stats["start_time"]
        self.logger.info("\n" + "=" * 60)
        self.logger.info("答题统计")
        self.logger.info("=" * 60)
        self.logger.info(f"总题目数: {self.stats['total_questions']}")
        self.logger.info(f"成功回答: {self.stats['answered']}")
        self.logger.info(f"失败次数: {self.stats['failed']}")
        self.logger.info(f"耗时: {duration}")
        if self.stats['total_questions'] > 0:
            success_rate = (self.stats['answered'] / self.stats['total_questions']) * 100
            self.logger.info(f"成功率: {success_rate:.1f}%")
        self.logger.info("=" * 60)


def main():
    """主函数"""
    # 设置日志
    log_file = setup_logging()
    logger = logging.getLogger(__name__)

    logger.info(f"日志文件: {log_file}")

    try:
        # 创建并运行答题机器人
        bot = AutoAnswerBot()
        bot.run(max_questions=100)

    except Exception as e:
        logger.error(f"程序异常退出: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
