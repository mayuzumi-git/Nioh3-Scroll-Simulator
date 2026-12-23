"use strict";

importScripts("../data/scroll_data.js", "scroll_sim.js", "planner.js", "counter_infer.js", "ps_calibration.js", "save_reader.js", "local_api.js");
onmessage = async ({
  data: {
    id,
    path,
    body
  }
}) => {
  try {
    postMessage({
      id,
      result: await Nioh3.localApi(path, body)
    });
  } catch (error) {
    postMessage({
      id,
      error: error.message
    });
  }
};
