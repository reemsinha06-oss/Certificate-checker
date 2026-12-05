"""Line a submitted certificate up with the genuine reference, so the two can be
compared pixel by pixel even when the submission is a screenshot, a crop, a
re-scaled export or a slightly skewed photo.

Method: SIFT keypoints on both images, Lowe's ratio test, then a RANSAC
homography (falls back to a similarity transform, then to a plain resize)."""
from __future__ import annotations

import threading
from dataclasses import dataclass

import cv2
import numpy as np

FEATURE_DIM = 1000   # long side used for keypoint matching


@dataclass
class Alignment:
    warped: np.ndarray        # submission in reference coordinates (BGR)
    coverage: np.ndarray      # uint8 mask, 255 where the submission covers the reference
    H: np.ndarray             # 3x3 matrix: submission pixels -> reference pixels
    method: str               # identity | homography | similarity | resize
    inliers: int
    quality: float            # 0..1 confidence in the alignment


_local = threading.local()


def _detector():
    # one SIFT instance per thread: OpenCV detectors are not guaranteed thread-safe
    if not hasattr(_local, "sift"):
        _local.sift = cv2.SIFT_create(nfeatures=4000)
    return _local.sift


def _small(img):
    h, w = img.shape[:2]
    f = FEATURE_DIM / max(h, w)
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    return cv2.resize(g, (round(w * f), round(h * f)), interpolation=cv2.INTER_AREA), f


def features(img):
    g, f = _small(img)
    kp, des = _detector().detectAndCompute(g, None)
    return kp, des, f


def _resize_to(src, ref):
    H_, W_ = ref.shape[:2]
    h, w = src.shape[:2]
    warped = cv2.resize(src, (W_, H_), interpolation=cv2.INTER_AREA)
    M = np.array([[W_ / w, 0, 0], [0, H_ / h, 0], [0, 0, 1]], np.float64)
    return warped, M


def align(src: np.ndarray, ref: np.ndarray, ref_feats=None, exact: bool = False) -> Alignment:
    H_, W_ = ref.shape[:2]
    full = np.full((H_, W_), 255, np.uint8)
    if exact:  # same PDF template rendered at the same size: nothing to estimate
        warped, M = _resize_to(src, ref)
        return Alignment(warped, full, M, "identity", 0, 1.0)

    kp1, des1, f1 = features(src)
    kp2, des2, f2 = ref_feats if ref_feats is not None else features(ref)
    good = []
    if des1 is not None and des2 is not None and len(kp1) >= 8 and len(kp2) >= 8:
        matcher = cv2.BFMatcher(cv2.NORM_L2)
        for pair in matcher.knnMatch(des1, des2, k=2):
            if len(pair) == 2 and pair[0].distance < 0.75 * pair[1].distance:
                good.append(pair[0])
    if len(good) >= 12:
        p1 = np.float32([kp1[m.queryIdx].pt for m in good]) / f1
        p2 = np.float32([kp2[m.trainIdx].pt for m in good]) / f2
        Hm, mask = cv2.findHomography(p1, p2, cv2.RANSAC, 6.0)
        if Hm is not None and _plausible(Hm, src.shape, ref.shape):
            inl = int(mask.sum())
            if inl >= max(12, 0.08 * len(good)):
                return _warp(src, ref, Hm, "homography", inl, len(good))
        A, mask = cv2.estimateAffinePartial2D(p1, p2, method=cv2.RANSAC, ransacReprojThreshold=6.0)
        if A is not None:
            Hm = np.vstack([A, [0, 0, 1]])
            inl = int(mask.sum())
            if _plausible(Hm, src.shape, ref.shape) and inl >= 12:
                return _warp(src, ref, Hm, "similarity", inl, len(good))
    warped, M = _resize_to(src, ref)
    return Alignment(warped, full, M, "resize", len(good), 0.2)


def _plausible(Hm, src_shape, ref_shape) -> bool:
    h, w = src_shape[:2]
    H_, W_ = ref_shape[:2]
    corners = np.float32([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
    try:
        pts = cv2.perspectiveTransform(corners, Hm).reshape(-1, 2)
    except cv2.error:
        return False
    if not cv2.isContourConvex(pts.astype(np.float32).reshape(-1, 1, 2)):
        return False
    area = cv2.contourArea(pts.astype(np.float32))
    return 0.3 * W_ * H_ <= area <= 3.0 * W_ * H_


def _warp(src, ref, Hm, method, inliers, n_good) -> Alignment:
    H_, W_ = ref.shape[:2]
    border = tuple(int(v) for v in np.median(src.reshape(-1, 3), axis=0))
    warped = cv2.warpPerspective(src, Hm, (W_, H_), flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_CONSTANT, borderValue=border)
    cov = cv2.warpPerspective(np.full(src.shape[:2], 255, np.uint8), Hm, (W_, H_),
                              flags=cv2.INTER_NEAREST, borderValue=0)
    cov = cv2.erode(cov, np.ones((5, 5), np.uint8))
    quality = float(min(1.0, inliers / 120.0) * (0.6 + 0.4 * min(1.0, inliers / max(n_good, 1) * 2)))
    return Alignment(warped, cov, Hm, method, inliers, quality)


def warp_hires(src_hires: np.ndarray, src_norm_shape, ref_norm_shape, H: np.ndarray,
               scale: float) -> np.ndarray:
    """Warp the high-resolution submission into a high-resolution reference frame
    (reference size x ``scale``) using the homography estimated at normal size."""
    hs, ws = src_hires.shape[:2]
    hn, wn = src_norm_shape[:2]
    S_src = np.diag([wn / ws, hn / hs, 1.0])
    S_ref = np.diag([scale, scale, 1.0])
    Hh = S_ref @ H @ S_src
    H_, W_ = ref_norm_shape[:2]
    out = (round(W_ * scale), round(H_ * scale))
    border = tuple(int(v) for v in np.median(src_hires[::8, ::8].reshape(-1, 3), axis=0))
    return cv2.warpPerspective(src_hires, Hh, out, flags=cv2.INTER_LINEAR,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=border)
