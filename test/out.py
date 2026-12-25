#for android 
import socket
import struct
import hashlib
import time
import numpy as np

class HighResAudioSender:
    def __init__(self, host: str, port: int, channels: int = 2, retry_interval: float = 3.0):
        self.host = host
        self.port = port
        self.channels = channels
        self.retry_interval = retry_interval
        self.sock = None
        self.seq_id = 0

    def connect_with_retry(self):
        """持續嘗試連線，若失敗則等待 3 秒後重試"""
        while True:
            try:
                if self.sock:
                    self.sock.close()
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(3.0) # 設定連線超時為 3 秒
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 262144)
                
                print(f"[連線中] 正在尋找接收端 {self.host}:{self.port}...")
                sock.connect((self.host, self.port))
                
                sock.settimeout(None) # 連線成功後切回阻塞模式以利高速串流
                self.sock = sock
                self.seq_id = 0
                print(f"[成功] 已連接至接收端 {self.host}:{self.port}！")
                return
            except (socket.error, TimeoutError) as e:
                print(f"[等待] 找不到接收端 ({e})，{self.retry_interval} 秒後重試...")
                time.sleep(self.retry_interval)

    def send_float32_frame(self, audio_array: np.ndarray):
        """發送單幀音訊，若途中斷線則自動觸發 3 秒重連"""
        if self.sock is None:
            self.connect_with_retry()

        pcm_view = memoryview(np.ascontiguousarray(audio_array, dtype='<f4')).cast('B')
        payload_len = len(pcm_view)
        timestamp_ns = time.perf_counter_ns()
        
        header = struct.pack('!IQI', self.seq_id, timestamp_ns, payload_len)
        
        hasher = hashlib.sha256()
        hasher.update(header)
        hasher.update(pcm_view)
        digest = hasher.digest()
        
        try:
            self.sock.sendall(header)
            self.sock.sendall(pcm_view)
            self.sock.sendall(digest)
            self.seq_id += 1
        except (socket.error, BrokenPipeError, ConnectionResetError) as e:
            print(f"[斷線] 傳輸中斷 ({e})，準備重新連線...")
            self.sock = None
            time.sleep(self.retry_interval)
            self.connect_with_retry()

    def close(self):
        if self.sock:
            self.sock.close()

# 測試運行
if __name__ == "__main__":
    sender = HighResAudioSender('127.0.0.1', 9000, channels=2, retry_interval=3.0)
    samples = np.zeros((960, 2), dtype='<f4') # 192kHz 5ms 雙聲道
    
    try:
        while True: # 持續運作
            t0 = time.perf_counter()
            sender.send_float32_frame(samples)
            elapsed = time.perf_counter() - t0
            if elapsed < 0.005:
                time.sleep(0.005 - elapsed)
    except KeyboardInterrupt:
        print("\n手動停止發送")
    finally:
        sender.close()
