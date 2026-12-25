#for android 
import socket
import struct
import hashlib
import time
import numpy as np

def recv_into_buffer(sock: socket.socket, view: memoryview):
    bytes_read = 0
    total_bytes = len(view)
    while bytes_read < total_bytes:
        n = sock.recv_into(view[bytes_read:])
        if n == 0:
            raise ConnectionError("發送端已關閉連線")
        bytes_read += n

def receive_highres_stream(port: int, channels: int = 2, wait_interval: float = 3.0):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(('0.0.0.0', port))
    server.listen(1)

    header_buf = bytearray(16)
    payload_buf = bytearray(65536)
    digest_buf = bytearray(32)
    
    header_view = memoryview(header_buf)
    payload_view = memoryview(payload_buf)
    digest_view = memoryview(digest_buf)

    while True: # 外層迴圈：持續接受新的發送端連線
        print(f"[待機] 正在監聽 Port {port}，等待音訊發送端連線...")
        conn, addr = server.accept()
        print(f"[連線] 已連接發送端：{addr}")
        
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262144)
        # 設定接收超時為 3 秒：若超過 3 秒沒收到音訊數據則觸發 TimeoutError
        conn.settimeout(wait_interval)

        try:
            while True:
                # 1. 讀取 16 Bytes 標頭
                recv_into_buffer(conn, header_view)
                seq_id, timestamp_ns, payload_len = struct.unpack('!IQI', header_view)
                
                # 2. 讀取音訊與 SHA-256
                current_pcm_view = payload_view[:payload_len]
                recv_into_buffer(conn, current_pcm_view)
                recv_into_buffer(conn, digest_view)
                
                # 3. 驗證 SHA-256
                hasher = hashlib.sha256()
                hasher.update(header_view)
                hasher.update(current_pcm_view)
                
                if hasher.digest() != digest_view:
                    print(f"[警告] 幀 #{seq_id} SHA-256 校驗失敗！輸出靜音")
                    continue
                    
                # 4. 零拷貝還原為 Float32 陣列並做安全限幅
                audio_frame = np.frombuffer(current_pcm_view, dtype='<f4').reshape(-1, channels)
                np.clip(audio_frame, -1.0, 1.0, out=audio_frame)
                
                if seq_id % 200 == 0:
                    print(f"[正常] 接收幀 #{seq_id} | 形狀: {audio_frame.shape}")

        except (ConnectionError, TimeoutError, socket.error) as e:
            print(f"[中斷/超時] {e}，等待 {wait_interval} 秒後重新待機...")
            conn.close()
            time.sleep(wait_interval)

if __name__ == "__main__":
    try:
        receive_highres_stream(9000, channels=2, wait_interval=3.0)
    except KeyboardInterrupt:
        print("\n手動停止接收")
