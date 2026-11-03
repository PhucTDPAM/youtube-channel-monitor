"""Điểm vào của Vercel: mọi đường dẫn đều đi qua đây, nên cả trang tĩnh cũng cần mật khẩu."""
from monitor import server

server.configure()


class handler(server.Handler):
    pass
