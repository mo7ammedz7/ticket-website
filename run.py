#Mohammed Alzahrani - 24052685
# run flask
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import app

if __name__ == "__main__":
    app.run(debug=True, port=5000)
