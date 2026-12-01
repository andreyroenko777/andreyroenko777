import argparse
from pathlib import Path

import joblib
import numpy as np
from sklearn.datasets import load_digits


def main():
    parser = argparse.ArgumentParser()
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--image", type=Path, help="CSV 8×8 со значениями пикселей от 0 до 16")
    inputs.add_argument("--example", type=int, help="номер изображения из набора Digits")
    args = parser.parse_args()

    if args.example is not None:
        dataset = load_digits()
        if not 0 <= args.example < len(dataset.images):
            parser.error("номер изображения выходит за пределы набора")
        pixels = dataset.images[args.example]
        print(f"Эталон · {dataset.target[args.example]}")
    else:
        try:
            pixels = np.loadtxt(args.image, delimiter=",")
        except (OSError, ValueError) as error:
            parser.error(str(error))

    if pixels.shape != (8, 8) or not np.all((pixels >= 0) & (pixels <= 16)):
        parser.error("ожидается матрица 8×8 со значениями пикселей от 0 до 16")

    model_path = Path("artifacts/model.joblib")
    if not model_path.is_file():
        parser.error("сначала запустите train.py")
    model = joblib.load(model_path)
    print(f"Распознанная цифра · {model.predict(pixels.reshape(1, -1))[0]}")


if __name__ == "__main__":
    main()
