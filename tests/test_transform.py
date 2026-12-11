"""Matrices 4×4 (tuples à plat, ligne par ligne) et repères."""
from __future__ import annotations

import math

import pytest

from src.core import transform as tf


def close(a, b, tol=1e-9):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def test_identity_and_translation():
    m = tf.translation(1, 2, 3)
    assert close(tf.apply_point(m, (0, 0, 0)), (1, 2, 3))
    assert close(tf.apply_vector(m, (1, 0, 0)), (1, 0, 0))
    assert tf.is_close(tf.mul(tf.identity(), m), m)


def test_rotation_and_inverse():
    r = tf.rot_z(90)
    assert close(tf.apply_point(r, (1, 0, 0)), (0, 1, 0))
    m = tf.chain(tf.translation(5, -2, 1), tf.rot_x(30), tf.rot_y(-45))
    assert tf.is_close(tf.mul(m, tf.inverse(m)), tf.identity(), 1e-9)


def test_rotation_about_center():
    r = tf.rotation((0, 0, 1), 180, (10, 0, 0))
    assert close(tf.apply_point(r, (0, 0, 0)), (20, 0, 0))


def test_euler_roundtrip():
    m = tf.from_euler_xyz(10, 20, 30, (1, 2, 3))
    rx, ry, rz = tf.to_euler_xyz(m)
    assert close((rx, ry, rz), (10, 20, 30), 1e-6)
    assert close(tf.get_translation(m), (1, 2, 3))


def test_from_frame_is_orthonormal():
    m = tf.from_frame((1, 1, 1), (1, 1, 0), (0, 0, 1))
    x = tf.apply_vector(m, (1, 0, 0))
    z = tf.apply_vector(m, (0, 0, 1))
    assert math.isclose(tf.norm(x), 1.0) and math.isclose(tf.dot(x, z), 0.0, abs_tol=1e-12)
    assert close(x, tf.normalize((1, 1, 0)))


def test_any_perpendicular():
    for v in ((1, 0, 0), (0, 0, 1), (0.3, -0.2, 0.9)):
        p = tf.any_perpendicular(v)
        assert math.isclose(tf.dot(p, tf.normalize(v)), 0.0, abs_tol=1e-12)
        assert math.isclose(tf.norm(p), 1.0)


def test_reflection():
    r = tf.reflection_matrix((0, 0, 0), (1, 0, 0))
    assert close(tf.apply_point(r, (3, 2, 1)), (-3, 2, 1))


def test_gp_trsf_roundtrip():
    m = tf.chain(tf.translation(1, 2, 3), tf.rot_z(37))
    assert tf.is_close(tf.from_gp_trsf(tf.to_gp_trsf(m)), m, 1e-9)


def test_transform_bounds():
    b = tf.transform_bounds(tf.rot_z(90), (0, 0, 0, 10, 2, 1))
    assert b == pytest.approx((-2, 0, 0, 0, 10, 1), abs=1e-9)
