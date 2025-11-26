"""
ADB 控制器模块 - 负责与 Android 设备通信
"""
import subprocess
import os
import time
import logging
from typing import Optional, Tuple

logger = logging.getLogger(__name__)


class ADBController:
    """ADB 控制器,用于截图和点击操作"""

    def __init__(self, device: Optional[str] = None, adb_path: Optional[str] = None):
        """
        初始化 ADB 控制器

        Args:
            device: 设备序列号,为空则自动检测
        """
        self.device = device
        self.adb_path = adb_path or os.environ.get("ADB_PATH") or "adb"
        self._check_adb()
        if not device:
            self.device = self._detect_device()

    def _check_adb(self):
        """检查 ADB 是否可用"""
        try:
            subprocess.run([self.adb_path, 'version'],
                          capture_output=True,
                          check=True,
                          timeout=5)
            logger.info("ADB 检查通过")
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            raise RuntimeError("ADB 未安装或不在 PATH 中,请先安装 Android SDK Platform Tools") from e

    def _detect_device(self) -> str:
        """
        自动检测连接的设备

        Returns:
            设备序列号
        """
        try:
            result = subprocess.run([self.adb_path, 'devices'],
                                   capture_output=True,
                                   text=True,
                                   check=True,
                                   timeout=5)

            lines = result.stdout.strip().split('\n')[1:]  # 跳过第一行标题
            devices = [line.split('\t')[0] for line in lines if '\tdevice' in line]

            if not devices:
                raise RuntimeError("未检测到连接的设备,请确保:\n"
                                 "1. 手机已通过 USB 连接或网络 ADB 连接\n"
                                 "2. 已开启 USB 调试模式\n"
                                 "3. 已授权此电脑调试")

            device = devices[0]
            if len(devices) > 1:
                logger.warning(f"检测到多个设备,使用第一个: {device}")
            else:
                logger.info(f"检测到设备: {device}")

            return device

        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"检测设备失败: {e}") from e

    def _run_adb_command(self, command: list, timeout: int = 10) -> str:
        """
        运行 ADB 命令

        Args:
            command: ADB 命令列表
            timeout: 超时时间(秒)

        Returns:
            命令输出
        """
        cmd = [self.adb_path]
        if self.device:
            cmd.extend(['-s', self.device])
        cmd.extend(command)

        try:
            result = subprocess.run(cmd,
                                   capture_output=True,
                                   text=True,
                                   check=True,
                                   timeout=timeout)
            return result.stdout.strip()
        except subprocess.CalledProcessError as e:
            logger.error(f"ADB 命令执行失败: {' '.join(cmd)}\n错误: {e.stderr}")
            raise RuntimeError(f"ADB 命令执行失败: {e.stderr}") from e

    def screenshot(self, save_path: str) -> bool:
        """
        截取手机屏幕

        Args:
            save_path: 保存路径

        Returns:
            是否成功
        """
        try:
            # 确保目录存在
            os.makedirs(os.path.dirname(save_path), exist_ok=True)

            # 直接通过管道方式获取截图，速度更快
            logger.debug("正在截取手机屏幕...")
            cmd = [self.adb_path]
            if self.device:
                cmd.extend(['-s', self.device])
            cmd.extend(['exec-out', 'screencap', '-p'])

            try:
                result = subprocess.run(cmd, capture_output=True, check=True, timeout=10)
                with open(save_path, 'wb') as f:
                    f.write(result.stdout)
                logger.debug(f"截图已保存: {save_path}")
                return True
            except:
                # 如果快速方法失败，回退到传统方法
                logger.debug("使用传统截图方法...")
                self._run_adb_command(['shell', 'screencap', '-p', '/sdcard/screenshot.png'], timeout=15)
                self._run_adb_command(['pull', '/sdcard/screenshot.png', save_path], timeout=15)
                # 清理手机上的截图（异步执行，不等待结果）
                subprocess.Popen([self.adb_path] + (['-s', self.device] if self.device else []) + ['shell', 'rm', '/sdcard/screenshot.png'])

            if os.path.exists(save_path):
                return True
            else:
                logger.error("截图文件未生成")
                return False

        except Exception as e:
            logger.error(f"截图失败: {e}")
            return False

    def tap(self, x: int, y: int, timeout: int = 5) -> bool:
        """
        在指定坐标点击
        尝试多种点击方式解决权限问题

        Args:
            x: X 坐标
            y: Y 坐标
            timeout: 超时时间(秒),默认5秒

        Returns:
            是否成功
        """
        logger.debug(f"点击坐标: ({x}, {y})")

        # 方法1: 尝试使用 input tap (最快)
        try:
            self._run_adb_command(['shell', 'input', 'tap', str(x), str(y)], timeout=timeout)
            return True
        except Exception as e:
            logger.debug(f"input tap 失败: {e}")

        # 方法2: 尝试使用 input touchscreen tap
        try:
            self._run_adb_command(['shell', 'input', 'touchscreen', 'tap', str(x), str(y)], timeout=timeout)
            return True
        except Exception as e:
            logger.debug(f"input touchscreen tap 失败: {e}")

        # 方法3: 使用 sendevent 模拟触摸 (需要root或特殊权限)
        try:
            if self._tap_with_sendevent(x, y, timeout):
                return True
        except Exception as e:
            logger.debug(f"sendevent 失败: {e}")

        logger.error("所有点击方法都失败了")
        return False

    def _tap_with_sendevent(self, x: int, y: int, timeout: int = 30) -> bool:
        """
        使用 sendevent 模拟点击

        Args:
            x: X 坐标
            y: Y 坐标
            timeout: 超时时间

        Returns:
            是否成功
        """
        try:
            # 获取触摸设备路径
            devices = self._run_adb_command(['shell', 'getevent', '-p'], timeout=10)

            # 查找触摸设备 (通常包含 touchscreen 或 touch_dev)
            touch_device = None
            for line in devices.split('\n'):
                if 'event' in line.lower() and any(x in line.lower() for x in ['touch', 'ts']):
                    touch_device = line.split(':')[0].strip()
                    break

            if not touch_device:
                # 尝试常见的触摸设备
                touch_device = '/dev/input/event2'

            logger.info(f"使用触摸设备: {touch_device}")

            # 发送触摸事件 (简化版本,可能需要根据设备调整)
            commands = [
                f'sendevent {touch_device} 3 57 1',  # ABS_MT_TRACKING_ID
                f'sendevent {touch_device} 3 53 {x}',  # ABS_MT_POSITION_X
                f'sendevent {touch_device} 3 54 {y}',  # ABS_MT_POSITION_Y
                f'sendevent {touch_device} 0 0 0',  # SYN_REPORT
                f'sendevent {touch_device} 3 57 -1',  # ABS_MT_TRACKING_ID (抬起)
                f'sendevent {touch_device} 0 0 0',  # SYN_REPORT
            ]

            for cmd in commands:
                self._run_adb_command(['shell', cmd], timeout=5)

            return True

        except Exception as e:
            logger.warning(f"sendevent 方法失败: {e}")
            return False

    def _tap_with_uiautomator(self, x: int, y: int, timeout: int = 30) -> bool:
        """
        使用 uiautomator 点击

        Args:
            x: X 坐标
            y: Y 坐标
            timeout: 超时时间

        Returns:
            是否成功
        """
        try:
            # 使用 uiautomator runtest 创建临时脚本
            # 这需要在设备上有 uiautomator 权限
            cmd = f"uiautomator runtest -e class android.test.InstrumentationTestCase#testClick -e x {x} -e y {y}"
            self._run_adb_command(['shell', cmd], timeout=timeout)
            return True
        except Exception as e:
            logger.warning(f"uiautomator 方法失败: {e}")
            return False

    def get_screen_size(self) -> Tuple[int, int]:
        """
        获取屏幕尺寸

        Returns:
            (宽度, 高度)
        """
        try:
            output = self._run_adb_command(['shell', 'wm', 'size'], timeout=15)
            # 输出格式: Physical size: 1080x2400
            size_str = output.split(':')[-1].strip()
            width, height = map(int, size_str.split('x'))
            logger.info(f"屏幕尺寸: {width}x{height}")
            return width, height
        except Exception as e:
            logger.warning(f"获取屏幕尺寸失败,使用默认值: {e}")
            return 1080, 2400

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int = 300) -> bool:
        """
        滑动操作

        Args:
            x1, y1: 起始坐标
            x2, y2: 结束坐标
            duration: 持续时间(毫秒)

        Returns:
            是否成功
        """
        try:
            logger.info(f"滑动: ({x1}, {y1}) -> ({x2}, {y2})")
            self._run_adb_command(['shell', 'input', 'swipe',
                                  str(x1), str(y1), str(x2), str(y2), str(duration)], timeout=30)
            return True
        except Exception as e:
            logger.error(f"滑动失败: {e}")
            return False
