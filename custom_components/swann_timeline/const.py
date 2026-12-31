"""Constants for Swann Recordings."""
DOMAIN = "swann_timeline"
CONF_CAMERAS = "cameras"       # {Home Assistant camera: its channel on the recorder}
CONF_SNAPSHOTS = "snapshots"   # take pictures between the clips?
CHANNELS = 16                  # how many the setup form offers
PART = 60   # longer recordings are handed out a minute at a time
SNAPSHOT_MINUTES = 15   # a picture of each camera this often (a divisor of 60) ...
SNAPSHOT_DAYS = 7       # ... kept this long; about 20 MB a day per 1080p camera
