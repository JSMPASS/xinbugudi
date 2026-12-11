# -*- coding: utf-8 -*-
"""星布谷地 · 上钩检测（复用开源项目训练好的 ONNX，class 0 = 上钩）

只做一件事：输入一张截图，输出上钩框。预处理/解码按 YOLO 标准：
letterbox -> blobFromImage(1/255, swapRB) -> session.run -> xywh->xyxy -> NMS

离线校验：
    python bite_detector.py --check <帧目录>
"""
import os
import sys
import glob
import time
import numpy as np
import cv2
import onnxruntime as ort

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = next((p for p in (os.path.join(HERE, '模型', 'best.onnx'),
                          os.path.join(HERE, 'models', 'best.onnx'))
                 if os.path.exists(p)), os.path.join(HERE, '模型', 'best.onnx'))

CONF = 0.30
# 尺寸选型实测（fishing03，310 帧）：
#   768x448 7.5FPS 置信0.89-0.90 | 672x384 9.8FPS 0.84-0.88
#   544x320 12.8FPS 0.78-0.86   | 448x256 16.6FPS 0.75-0.81   —— 四档全部命中 [68,69,141]
# 取 544x320：帧率翻倍，咬钩 0.4s 窗口内可采 5-6 帧（768 档只有 3 帧）
TARGET_HW = (320, 544)


class BiteDetector:
    def __init__(self, model_path=None, conf=CONF, use_cuda=False):
        path = model_path or MODEL
        providers = ['CPUExecutionProvider']
        if use_cuda:
            avail = ort.get_available_providers()
            if 'CUDAExecutionProvider' in avail:
                providers = ['CUDAExecutionProvider', 'CPUExecutionProvider']
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        self.sess = None
        if use_cuda and 'CUDAExecutionProvider' in ort.get_available_providers():
            try:
                self.sess = ort.InferenceSession(path, sess_options=opts,
                                                 providers=['CUDAExecutionProvider'])
            except Exception as e:
                print(f'CUDA 会话建立失败，回退 CPU：{str(e)[:80]}')
                self.sess = None
        if self.sess is None:
            self.sess = ort.InferenceSession(path, sess_options=opts,
                                             providers=['CPUExecutionProvider'])
        self.input_name = self.sess.get_inputs()[0].name
        self.shape = self.sess.get_inputs()[0].shape
        self.conf = conf

    def _letterbox(self, img):
        h, w = img.shape[:2]
        th, tw = TARGET_HW
        gain = min(tw / w, th / h)
        nw, nh = round(w * gain), round(h * gain)
        if (w, h) != (nw, nh):
            img = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        pw, ph = tw - nw, th - nh
        left, top = pw / 2, ph / 2
        img = cv2.copyMakeBorder(img, round(top - .1), round(top + .1),
                                 round(left - .1), round(left + .1),
                                 cv2.BORDER_CONSTANT, value=(114, 114, 114))
        return img, gain, left, top

    def detect(self, img):
        boxed, gain, pad_x, pad_y = self._letterbox(img)
        blob = cv2.dnn.blobFromImage(boxed, 1.0 / 255.0, swapRB=True, crop=False)
        out = self.sess.run(None, {self.input_name: blob})[0]
        pred = np.asarray(out)
        if pred.ndim == 3:
            pred = pred[0]
        if pred.shape[0] < pred.shape[1]:
            pred = pred.transpose(1, 0)
        if pred.shape[1] < 5:
            return []
        xywh = pred[:, :4]
        scores_all = pred[:, 4:]
        cls = np.argmax(scores_all, axis=1)
        score = scores_all[np.arange(len(scores_all)), cls]
        keep = (cls == 0) & (score >= self.conf)
        if not np.any(keep):
            return []
        xywh, score = xywh[keep], score[keep]
        boxes = []
        for cx, cy, bw, bh in xywh:
            x1 = (cx - bw / 2 - pad_x) / gain
            y1 = (cy - bh / 2 - pad_y) / gain
            x2 = (cx + bw / 2 - pad_x) / gain
            y2 = (cy + bh / 2 - pad_y) / gain
            boxes.append([max(0, round(x1)), max(0, round(y1)),
                          max(0, round(x2 - x1)), max(0, round(y2 - y1))])
        idx = cv2.dnn.NMSBoxes(boxes, [float(s) for s in score], self.conf, 0.7)
        res = []
        for i in np.asarray(idx).reshape(-1):
            i = int(i)
            x, y, w, h = boxes[i]
            res.append((x, y, w, h, float(score[i])))
        return res


def check(frame_dir):
    det = BiteDetector()
    print('model input', det.shape)
    files = sorted(glob.glob(os.path.join(frame_dir, 'a*.jpg')))
    print('frames', len(files))
    hits = 0
    t0 = time.time()
    for i, f in enumerate(files):
        img = cv2.imdecode(np.fromfile(f, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        boxes = det.detect(img)
        if boxes:
            hits += 1
            top = max(boxes, key=lambda b: b[4])
            print(f'{i+1:4d} {os.path.basename(f)} 上钩框={len(boxes)} 最高={top[4]:.3f} 位置=({top[0]},{top[1]},{top[2]}x{top[3]})')
    dt = time.time() - t0
    print(f'命中帧 {hits}/{len(files)}  平均 {dt/max(len(files),1)*1000:.0f} ms/帧')
    return 0


if __name__ == '__main__':
    if '--check' in sys.argv:
        sys.exit(check(sys.argv[sys.argv.index('--check') + 1]))
    d = BiteDetector()
    print('model loaded, input', d.shape)
