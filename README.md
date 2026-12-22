# LoRa Sensor Network

Four sensor nodes around a house send temperature and humidity readings over LoRa to one receiver. The receiver passes the data to a Raspberry Pi, which saves it and shows it on a web dashboard.

![Dashboard](Images/Dashboard%201.png)

During testing all 4 nodes stayed online and every packet got through over 24 hours.

## How it works

- Each node is a Heltec ESP32 LoRa board with a DHT11 sensor. It reads the sensor and sends a numbered packet.
- The receiver replies with an acknowledgement. If a node does not get one, it sends the packet again.
- The Raspberry Pi reads the packets over serial, checks for faulty sensor readings and saves everything in a SQLite database.
- A Flask web app shows live readings, node status and history. It has a login page with viewer and admin accounts.

![Circuit diagram](Images/Circuit%20Diagram.png)

## Files

- `Code/Sender_1` to `Code/Sender_4` are the node codes (only the node ID changes)
- `Code/Receiver` is the receiver code
- `Code/RPI` has the Raspberry Pi code: `Gateway.py` saves the data and `App.py` runs the dashboard

## Running the dashboard

On the Raspberry Pi:

```
pip install flask python-dotenv pyserial werkzeug
cd Code/RPI
python Change_password.py
python Gateway.py
python App.py
```

The passwords are kept in a `.env` file on the Pi, which is not uploaded here.

IoT course project, BITS Pilani (Oct to Nov 2026)
