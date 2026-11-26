FROM python:3.12-slim

RUN useradd --system --uid 10001 --no-create-home np
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY static ./static
# 手元のファイルの権限にかかわらず、実行ユーザーが読めるようにする
RUN chmod -R a+rX /app && mkdir /data && chown np /data
USER np

CMD ["python", "run.py"]
